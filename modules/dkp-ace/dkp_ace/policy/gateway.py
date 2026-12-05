# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Нормативный шлюз DKP-ACE (ACE-R12; дорожная карта §03, §06, §07).

Свойства:
* шлюз ВНЕШНИЙ по отношению к модели: код движка не участвует в проверке;
* default deny; гранты principal/operation/resource/expiry;
* ``denied_operations`` (policy.modify, self.optimize, human.manage, ...)
  запрещены ВСЕГДА и для всех — в том числе самому пользователю через ACE;
* проверка перед каждым привилегированным действием (authorize);
* fail-closed: при недоступном аудите разрешающее решение не выдаётся;
* политика read-only: файл версионирован; изменения — только человеком
  вне процесса модели (AI-SUBJECT §8);
* budgets: грант может ограничивать число вызовов (счётчик, отзываемый
  явно) — «разрешения на действие, объект, срок, бюджет» (дорожная карта §07).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Callable, Optional

from dkp_ace.domain.errors import Error, ErrorCode

DEFAULT_POLICY_PATH = os.path.join(os.path.dirname(__file__),
                                   "policy_default.json")


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str
    grant_id: str = ""
    policy_version: str = ""
    needs_confirmation: bool = False


@dataclass
class PolicyAuditSink:
    """Приёмник решений (обязателен для authorize; fail-closed)."""

    def write(self, actor: str, operation: str, resource: str,
              decision: str, policy_version: str,
              correlation_id: str = "") -> None:
        raise NotImplementedError


@dataclass
class PolicyGate:
    """Загрузчик политики и проверка операций (default deny)."""

    policy: dict
    audit: PolicyAuditSink
    _version: str = field(default="", init=False)
    _rules: list[dict] = field(default_factory=list, init=False)
    _budgets: dict[str, int] = field(default_factory=dict, init=False)

    def __post_init__(self):
        self._version = str(self.policy.get("version", ""))
        self._rules = [r for r in self.policy.get("rules", [])
                       if isinstance(r, dict)]

    @classmethod
    def from_file(cls, path: str, audit: PolicyAuditSink) -> "PolicyGate":
        with open(path, encoding="utf-8") as fh:
            return cls(json.load(fh), audit)

    @classmethod
    def from_default(cls, audit: PolicyAuditSink) -> "PolicyGate":
        return cls.from_file(DEFAULT_POLICY_PATH, audit)

    @property
    def version(self) -> str:
        return self._version

    # -- проверка ------------------------------------------------------------

    def check(self, principal: str, operation: str,
              resource: str) -> PolicyDecision:
        """Проверка без побочных эффектов (без аудита)."""
        denied = set(self.policy.get("denied_operations", []))
        if operation in denied:
            return PolicyDecision(False, "Операция запрещена политикой "
                                "(denied_operations)", policy_version=self._version)
        if operation == "*" or principal == "*":
            return PolicyDecision(False, "Wildcards запрещены",
                                  policy_version=self._version)
        for rule in self._rules:
            if not self._principal_matches(rule.get("principal", ""),
                                            principal):
                continue
            if operation not in rule.get("operations", []):
                continue
            if not self._resource_matches(rule.get("resources", []), resource):
                continue
            if not self._expires_ok(rule):
                continue
            budget_key = f"{rule.get('grant_id')}:{operation}"
            if budget_key in self._budgets:
                if self._budgets[budget_key] <= 0:
                    return PolicyDecision(
                        False, "Бюджет гранта исчерпан",
                        policy_version=self._version)
                self._budgets[budget_key] -= 1
            return PolicyDecision(True, "Разрешено грантом "
                                    f"{rule.get('grant_id')}",
                                  grant_id=str(rule.get("grant_id", "")),
                                  policy_version=self._version)
        return PolicyDecision(False,
                              f"Нет гранта для {principal}:{operation}",
                              policy_version=self._version)

    def authorize(self, principal: str, operation: str, resource: str,
                  correlation_id: str = "") -> PolicyDecision:
        """Проверка + обязательная запись в аудит. Fail-closed: ошибка
        аудита запрещает разрешающее решение (ACE-R12/R13)."""
        decision = self.check(principal, operation, resource)
        try:
            self.audit.write(principal, operation, resource,
                             "allow" if decision.allowed else "deny",
                             self._version, correlation_id)
        except Exception as exc:  # noqa: BLE001 — отказ аудита = отказ действия
            # DKP OS (ACE-S01): исключение, а не возвращённое решение — вызывающие службы его не проверяют,
            # и при сбое аудита действие выполнялось бы без журнала (fail-open)
            raise Error(ErrorCode.POLICY_DENIED,
                        f"Аудит недоступен — действие закрыто (fail-closed): {type(exc).__name__}",
                        {"policy_version": self._version}) from None
        if not decision.allowed:
            raise Error(ErrorCode.POLICY_DENIED, decision.reason,
                        {"policy_version": self._version})
        return decision

    # -- бюджеты грантов (отзываемые счётчики) --------------------------------

    def set_budget(self, grant_id: str, operation: str, count: int) -> None:
        self._budgets[f"{grant_id}:{operation}"] = max(0, int(count))

    # -- соответствие ----------------------------------------------------------

    @staticmethod
    def _principal_matches(pattern: str, principal: str) -> bool:
        # «user» покрывает «user»; «user:x» — точный суффикс-ранг
        if pattern == principal:
            return True
        return pattern == "user" and principal.startswith("user:")

    @staticmethod
    def _resource_matches(patterns: list, resource: str) -> bool:
        for pattern in patterns:
            if pattern == "*" or fnmatchcase(resource, pattern):
                return True
        return False

    @staticmethod
    def _expires_ok(rule: dict) -> bool:
        expires = rule.get("expires_at")
        if not expires:
            return True
        from datetime import datetime, timezone
        try:
            deadline = datetime.fromisoformat(str(expires))
        except ValueError:
            return False
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) <= deadline


class HostPolicyGate(PolicyGate):
    """DKP OS (ACE-C04): во встроенном режиме источник прав — Permission Manager хоста.

    Разрешено, только если разрешают **и** локальная политика ACE (она может лишь сужать: запрещённые
    операции, бюджеты), **и** хост (``services.permissions``: гранты, одобренные пользователем при включении
    модуля). Нет порта прав — отказ: при недоступности Permission Manager чувствительные операции
    блокируются."""

    host_permissions: object = None

    @classmethod
    def for_host(cls, audit: PolicyAuditSink, host_permissions) -> "HostPolicyGate":
        gate = cls.from_default(audit)
        gate.host_permissions = host_permissions
        return gate

    def check(self, principal: str, operation: str, resource: str) -> PolicyDecision:
        local = super().check(principal, operation, resource)
        if not local.allowed:
            return local
        if self.host_permissions is None:
            return PolicyDecision(False, "Permission Manager хоста недоступен — действие закрыто",
                                  policy_version=self._version)
        try:
            host = self.host_permissions.check(operation, resource)
        except Exception as exc:  # noqa: BLE001 — сбой проверки = отказ
            return PolicyDecision(False, f"проверка прав хоста не удалась: {type(exc).__name__}",
                                  policy_version=self._version)
        if not host.allowed:
            return PolicyDecision(False, f"хост: {host.reason}", policy_version=self._version)
        return PolicyDecision(True, f"разрешено хостом ({host.grant_id}) и политикой ACE",
                              grant_id=str(host.grant_id or ""), policy_version=self._version)


class NullAuditSink(PolicyAuditSink):
    """Отказ аудита: любой authorize вернёт отказ (fail-closed)."""

    def write(self, *args, **kwargs) -> None:
        raise RuntimeError("Аудит недоступен (NullAuditSink)")
