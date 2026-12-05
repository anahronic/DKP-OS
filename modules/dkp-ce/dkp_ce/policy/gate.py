# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Policy Gate — независимый детерминированный сервис авторизации (ТЗ §9).

Свойства:
* **default deny**: действие разрешено только явным grant;
* политика — версионированный JSON, зафиксированный по SHA-256; для агента
  (модели, автоматизаций) read-only, изменение — только владельцем по
  процедуре DKP-4-UPGRADE-001;
* **fail-closed**: если политика или журнал аудита недоступны/повреждены,
  все привилегированные пути запрещаются;
* каждый вызов пишется в аудит (actor, operation, resource, decision,
  policy_version, correlation_id);
* одни и те же правила применяются в сервисах приложения и на сервере Hub —
  не только в UI.

Гранты ограничены актёром, операцией, ресурсом и сроком (expiry).
"""
from __future__ import annotations

import fnmatch
import json
import threading
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Optional, Protocol

from dkp_ce.domain.errors import DomainErrorCode, Error
from dkp_ce.domain.model import AuditEvent, canonical_json, sha256_hex, to_iso, utc_now

FORBIDDEN_OPERATIONS = {
    "policy.modify", "policy.bypass", "release.sign",
    "review.self_approve", "tracking.inject",
}


@dataclass(frozen=True)
class Actor:
    """Кто выполняет операцию.

    Примеры: ``local_user``, ``local_user:network_enabled``, ``hub_user:reviewer``,
    ``ace_adapter``, ``sandbox_runner``. Роли — суффикс после двоеточия.
    """
    id: str
    kind: str = "local_user"

    @classmethod
    def local_user(cls, network_enabled: bool = False) -> "Actor":
        ident = "local_user:network_enabled" if network_enabled else "local_user"
        return cls(id=ident, kind="local_user")

    @classmethod
    def hub_user(cls, user_id: str, roles: list[str]) -> "Actor":
        role = roles[0] if roles else "user"
        return cls(id=f"hub_user:{role}", kind="hub_user")

    @classmethod
    def service(cls, name: str) -> "Actor":
        """Служебный актор: ``service:<name>`` (напр. service:hub, service:sandbox)."""
        return cls(id=f"service:{name}", kind="service")


@dataclass(frozen=True)
class Decision:
    """Решение шлюза. ``grant_id`` — какой grant разрешил (для аудита)."""
    allowed: bool
    policy_version: str
    reason: str = ""
    grant_id: str = ""

    def __bool__(self) -> bool:
        return self.allowed


class AuditSink(Protocol):
    """Куда пишется аудит. Реализация — в storage; отказ -> fail-closed."""

    def append(self, event: AuditEvent) -> None: ...


class _NullAudit:
    """Аудит, который всегда «недоступен»: приводит к fail-closed."""

    def append(self, event: AuditEvent) -> None:
        raise Error(DomainErrorCode.AUDIT_UNAVAILABLE, "Аудит не настроен")


class PolicyGate:
    """Детерминированный шлюз полномочий.

    Потокобезопасен. Экземпляр создаётся явно (DI), глобального singleton нет.
    """

    def __init__(self, policy_document: dict, audit: Optional[AuditSink] = None,
                 now: Callable[[], Any] = utc_now):
        self._lock = threading.RLock()
        self._now = now
        self._audit = audit or _NullAudit()
        self._doc = self._validate_document(policy_document)
        self._policy_version = str(self._doc["version"])
        self._policy_sha256 = sha256_hex(
            canonical_json(self._doc).encode("utf-8"))
        # гранты в порядке файла; expiry проверяется на каждый вызов
        self._grants = list(self._doc.get("rules", []))
        self._denied = {str(r.get("operation")) for r in self._doc.get("denied_operations", [])}
        self._denied |= FORBIDDEN_OPERATIONS

    # -- загрузка и валидация ----------------------------------------------

    @staticmethod
    def _validate_document(doc: dict) -> dict:
        if not isinstance(doc, dict):
            raise Error(DomainErrorCode.POLICY_UNAVAILABLE, "Политика: ожидается JSON-объект")
        for key in ("policy_id", "version", "rules"):
            if key not in doc:
                raise Error(DomainErrorCode.POLICY_UNAVAILABLE, f"Политика: нет поля {key!r}")
        if not isinstance(doc["rules"], list):
            raise Error(DomainErrorCode.POLICY_UNAVAILABLE, "Политика: rules должен быть списком")
        seen_ids: set[str] = set()
        for i, grant in enumerate(doc["rules"]):
            for key in ("grant_id", "actors", "operations", "resources"):
                if key not in grant:
                    raise Error(DomainErrorCode.POLICY_UNAVAILABLE,
                                f"Политика: grant[{i}] без {key!r}")
            if grant["grant_id"] in seen_ids:
                raise Error(DomainErrorCode.POLICY_UNAVAILABLE,
                            f"Политика: дубликат grant_id {grant['grant_id']!r}")
            seen_ids.add(grant["grant_id"])
            if grant.get("expires_at") is not None:
                to_iso_parse = grant["expires_at"]
                if not isinstance(to_iso_parse, str):
                    raise Error(DomainErrorCode.POLICY_UNAVAILABLE,
                                f"Политика: expires_at grant {grant['grant_id']!r} должен быть строкой ISO-8601")
        return doc

    @classmethod
    def from_file(cls, path: str, audit: Optional[AuditSink] = None) -> "PolicyGate":
        try:
            with open(path, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            raise Error(DomainErrorCode.POLICY_UNAVAILABLE,
                        f"Политика недоступна/повреждена: {exc}") from exc
        return cls(doc, audit=audit)

    # -- свойства ------------------------------------------------------------

    @property
    def version(self) -> str:
        return self._policy_version

    @property
    def policy_sha256(self) -> str:
        return self._policy_sha256

    @property
    def audit(self) -> AuditSink:
        return self._audit

    def reload(self, policy_document: dict) -> None:
        """Перезагрузить политику (вызывает только владелец/инфраструктура, не агент)."""
        with self._lock:
            self._doc = self._validate_document(policy_document)
            self._policy_version = str(self._doc["version"])
            self._policy_sha256 = sha256_hex(canonical_json(self._doc).encode("utf-8"))
            self._grants = list(self._doc.get("rules", []))
            self._denied = {str(r.get("operation")) for r in self._doc.get("denied_operations", [])}
            self._denied |= FORBIDDEN_OPERATIONS

    # -- основная проверка ----------------------------------------------------

    @staticmethod
    def _match(pattern: str, value: str) -> bool:
        """Сопоставление ресурса/операции по шаблону (fnmatch: ``*`` и ``:``-категории)."""
        if pattern == "*":
            return True
        if pattern.endswith(":*"):
            return value.startswith(pattern[:-1])
        return fnmatch.fnmatchcase(value, pattern)

    def _grant_active(self, grant: dict) -> bool:
        expires = grant.get("expires_at")
        if expires is None:
            return True
        return to_iso(self._now()) < expires

    def authorize(self, actor: Actor, operation: str, resource: str = "*",
                  correlation_id: str = "") -> Decision:
        """Проверить (actor, operation, resource) на привилегированном пути.

        Default deny + обязательная запись в аудит; недоступный аудит
        запрещает разрешающее решение (fail-closed, ТЗ §9).
        """
        decision = self._decide(actor, operation, resource)
        self._write_audit(actor, operation, resource, decision, correlation_id)
        if not decision.allowed:
            raise Error(DomainErrorCode.POLICY_DENIED,
                        f"Запрещено: {operation} над {resource} для {actor.id}",
                        details={"policy_version": decision.policy_version,
                                 "reason": decision.reason})
        return decision

    def check(self, actor: Actor, operation: str, resource: str = "*",
              correlation_id: str = "") -> Decision:
        """Рекомендательный запрос доступности (для UI). Не выдаёт прав и не
        пишет аудит: реальное действие всё равно проходит через authorize()."""
        return self._decide(actor, operation, resource)

    def _decide(self, actor: Actor, operation: str, resource: str) -> Decision:
        with self._lock:
            if operation in self._denied:
                return Decision(False, self._policy_version,
                                f"операция запрещена политикой: {operation}")
            for grant in self._grants:
                if actor.id not in grant["actors"]:
                    continue
                if not self._grant_active(grant):
                    continue
                if not any(self._match(op, operation) for op in grant["operations"]):
                    continue
                if not any(self._match(res, resource) for res in grant["resources"]):
                    continue
                return Decision(True, self._policy_version, grant_id=grant["grant_id"])
            return Decision(False, self._policy_version,
                            "нет покрывающего гранта (default deny)")

    def _write_audit(self, actor: Actor, operation: str, resource: str,
                     decision: Decision, correlation_id: str) -> None:
        event = AuditEvent(
            event_id=uuid.uuid4().hex,
            actor=actor.id,
            operation=operation,
            resource=resource,
            decision="allow" if decision.allowed else "deny",
            policy_version=decision.policy_version,
            created_at=to_iso(self._now()),
            correlation_id=correlation_id,
            metadata={"grant_id": decision.grant_id} if decision.grant_id else {},
        )
        try:
            self._audit.append(event)
        except Exception as exc:
            # Fail-closed (ТЗ §9): недоступный аудит запрещает привилегированный путь.
            # Запрещающее решение остаётся запрещающим; разрешающее подменяем ошибкой.
            if decision.allowed:
                raise Error(DomainErrorCode.AUDIT_UNAVAILABLE,
                            f"Аудит недоступен, операция запрещена: {exc}") from exc
