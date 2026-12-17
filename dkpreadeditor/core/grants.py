# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Единая модель прав: гранты с ресурсом, сроком и отзывом (контракт 4 «Permission Manager», A8).

Кто (``principal``: ``user``, ``agent:claude``, ``plugin:dkp-ce``…) может выполнить какую операцию
(``command.read``, ``command.write``, ``command.exec``, ``command.net``, ``command.dangerous``,
``fs.read``, ``fs.write``, ``proc.exec``, ``net.connect``, ``secret.read``…) над каким ресурсом
(``command:git.status``, ``fs:<рабочая область>/<путь>``, ``net:host:api.github.com``…).

* **Запрещено по умолчанию** (CT-PRM-001): без действующего гранта — отказ.
* Грант действует до ``expires_at`` (UTC, ISO 8601) — истёкший не действует (CT-PRM-002); ``revoke``
  действует немедленно — следующий вызов получает отказ (CT-HST-003). Шаблоны в ``principal`` и
  ``resources`` — как в ``fnmatch`` (``agent:*``, ``command:git.*``).
* ``authorize`` записывает каждое решение в аудит (контракт 12); если аудит недоступен или не
  настроен, разрешающее решение не выдаётся (fail-closed, CT-PRM-003).
* Выдают и отзывают гранты только хост и пользователь через интерфейс хоста; подсистема получает
  ``scoped(principal)`` — проверка и авторизация **только своих** операций, без выдачи (CT-PRM-004).
* Опасные операции (``*.dangerous``) требуют подтверждения при каждом вызове даже при гранте
  (CT-PRM-005).
* Ресурсы ``fs:<id>/<путь>`` проверяются службой рабочих областей: ``..``, абсолютные пути и
  символические ссылки за пределы области — отказ (CT-PRM-006).

Модуль не импортирует Qt.
"""
from __future__ import annotations

import fnmatch
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from .api import ContractError
from .events import current_correlation, new_id

CONTRACT_VERSION = "1.0"
POLICY_VERSION = "1"
OPERATION = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")


def _utc(ts: str | None) -> datetime | None:
    if not ts:
        return None
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def always_confirm(operation: str) -> bool:
    return operation.endswith(".dangerous")


@dataclass(frozen=True)
class Grant:
    grant_id: str
    principal: str
    operations: tuple
    resources: tuple
    expires_at: str | None = None
    confirm: bool = True
    issued_by: str = "user"
    note: str = ""

    def __post_init__(self):
        object.__setattr__(self, "operations", tuple(self.operations))
        object.__setattr__(self, "resources", tuple(self.resources))
        for op in self.operations:
            if not OPERATION.match(op.replace("*", "x")):
                raise ValueError(f"недопустимая операция: {op!r}")
        if not self.principal or not self.operations or not self.resources:
            raise ValueError("грант: нужны principal, operations и resources")
        _utc(self.expires_at)   # проверка формата

    def expired(self, now: datetime | None = None) -> bool:
        exp = _utc(self.expires_at)
        return exp is not None and (now or datetime.now(timezone.utc)) >= exp

    def covers(self, principal: str, operation: str, resource: str) -> bool:
        return (fnmatch.fnmatchcase(principal, self.principal)
                and any(fnmatch.fnmatchcase(operation, o) for o in self.operations)
                and any(fnmatch.fnmatchcase(resource, r) for r in self.resources))


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    grant_id: str = ""
    needs_confirmation: bool = False


class PermissionManager:
    def __init__(self, audit=None, workspaces=None, clock: Callable[[], datetime] | None = None):
        self.audit = audit
        self.workspaces = workspaces
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._grants: dict[str, Grant] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ выдача и отзыв (только хост)
    def grant(self, principal: str, operations, resources, *, expires_at: str | None = None,
              ttl_seconds: float | None = None, confirm: bool = True, issued_by: str = "user",
              note: str = "") -> Grant:
        if ttl_seconds is not None:
            expires_at = _iso(self._clock() + timedelta(seconds=ttl_seconds))
        g = Grant(new_id(), principal, tuple(operations), tuple(resources), expires_at, confirm, issued_by, note)
        with self._lock:
            self._grants[g.grant_id] = g
        self._audit_admin("permission.grant", g, issued_by)
        return g

    def revoke(self, grant_id: str, reason: str = "", by: str = "user") -> bool:
        with self._lock:
            g = self._grants.pop(grant_id, None)
        if g is not None:
            self._audit_admin("permission.revoke", g, by, reason=reason)
        return g is not None

    def revoke_where(self, predicate: Callable[[Grant], bool], reason: str = "", by: str = "user") -> int:
        with self._lock:
            ids = [i for i, g in self._grants.items() if predicate(g)]
        return sum(1 for i in ids if self.revoke(i, reason, by))

    def grants(self, principal: str | None = None) -> list[Grant]:
        now = self._clock()
        with self._lock:
            items = list(self._grants.values())
        return [g for g in items if not g.expired(now)
                and (principal is None or fnmatch.fnmatchcase(principal, g.principal))]

    def _audit_admin(self, operation, g: Grant, actor, **meta):
        if self.audit is None:
            return
        try:
            self.audit.record(actor, operation, f"grant:{g.grant_id}", "done", principal=g.principal,
                              operations=list(g.operations), resources=list(g.resources),
                              expires_at=g.expires_at or "", note=g.note, **meta)
        except Exception:
            pass   # отзыв и выдача действуют и без записи; разрешения без аудита не выдаются (authorize)

    # ------------------------------------------------------------------ решения
    def _normalize(self, resource: str) -> str:
        if not resource.startswith("fs:"):
            return resource
        ws_id, _, rel = resource[3:].partition("/")
        if self.workspaces is None:
            raise ContractError("unavailable", "служба рабочих областей недоступна")
        path = self.workspaces.resolve(ws_id, rel or ".")   # отказ при выходе за область
        ws = self.workspaces.get(ws_id)
        import os
        rel_norm = os.path.relpath(path, ws.root).replace(os.sep, "/")
        return f"fs:{ws_id}/{'' if rel_norm == '.' else rel_norm}"

    def check(self, principal: str, operation: str, resource: str) -> Decision:
        """Решение без побочных эффектов и без подтверждения."""
        if not principal or not operation or not resource:
            return Decision(False, "неполный запрос")
        try:
            resource = self._normalize(resource)
        except ContractError as e:
            return Decision(False, e.message or e.code)
        best = None
        for g in self.grants(principal):
            if g.covers(principal, operation, resource):
                if best is None or (best.confirm and not g.confirm):
                    best = g
        if best is None:
            return Decision(False, "нет разрешения (запрещено по умолчанию)")
        needs = best.confirm or always_confirm(operation)
        return Decision(True, "разрешено грантом", best.grant_id, needs)

    def authorize(self, principal: str, operation: str, resource: str, *, correlation_id: str = "",
                  confirm: Callable[[str], bool] | None = None) -> Decision:
        """Окончательное решение непосредственно перед действием: грант, подтверждение, аудит.

        QA-002-001: подтверждение может длиться сколько угодно (пользователь думает), поэтому после
        ``confirm()`` грант проверяется **заново**: отозванный или истёкший за это время грант даёт отказ."""
        d = self.check(principal, operation, resource)
        if d.allowed and d.needs_confirmation:
            ok = False
            if confirm is not None:
                try:
                    ok = bool(confirm(f"{principal}: {operation} {resource}"))
                except Exception:
                    ok = False
            if not ok:
                d = Decision(False, "пользователь не подтвердил действие", d.grant_id, True)
            else:
                again = self.check(principal, operation, resource)
                if not again.allowed:
                    d = Decision(False, "разрешение отозвано или истекло во время подтверждения", d.grant_id, True)
                else:
                    d = Decision(True, again.reason, again.grant_id, True)
        cid = correlation_id or current_correlation()
        if self.audit is None:
            return Decision(False, "журнал аудита не настроен", d.grant_id) if d.allowed else d
        try:
            self.audit.record(principal, operation, resource, "allow" if d.allowed else "deny",
                              correlation_id=cid, policy_version=POLICY_VERSION, reason=d.reason,
                              grant=d.grant_id, confirmed=d.needs_confirmation and d.allowed)
        except Exception:
            if d.allowed:
                return Decision(False, "журнал аудита недоступен", d.grant_id)
        return d

    def scoped(self, principal: str) -> "ScopedPermissions":
        return ScopedPermissions(self, principal)


class ScopedPermissions:
    """Порт ``permissions`` подсистемы: только свои проверки, без выдачи и отзыва грантов."""

    def __init__(self, manager: PermissionManager, principal: str):
        self._m, self.principal = manager, principal
        self.closed = False

    def _alive(self):
        if self.closed:
            raise ContractError("unavailable", "модуль отключён")

    def check(self, operation: str, resource: str) -> Decision:
        self._alive()
        return self._m.check(self.principal, operation, resource)

    def authorize(self, operation: str, resource: str, *, correlation_id: str = "",
                  confirm: Callable[[str], bool] | None = None) -> Decision:
        self._alive()
        return self._m.authorize(self.principal, operation, resource, correlation_id=correlation_id, confirm=confirm)

    def grants(self) -> list[Grant]:
        self._alive()
        return [g for g in self._m.grants(self.principal)]

    def close(self):
        self.closed = True


MANAGER = PermissionManager()
"""Общий менеджер прав приложения (оболочка задаёт аудит и рабочие области при запуске)."""
