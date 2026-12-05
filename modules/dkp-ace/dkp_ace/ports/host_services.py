# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Типизированные порты HostServices (DKP_CORE_CONTRACTS v1.0-draft).

Структуры и протоколы соответствуют references/DKP_CORE_CONTRACTS.md
(контракты 1–17). DKP-ACE не импортирует внутренности DKP-OS и не
изменяет контракты: это локальная типизация, согласованная с черновиком
1.0-draft; несовпадения фиксируются в docs/HOST_CONTRACT_MAPPING.md.

Встроенный режим (EmbeddedHostAdapter) передаёт службы хоста как есть;
отсутствующая служба = None => зависящая функция честно отключается.
Standalone-режим (adapters/host_standalone.py) реализует те же порты
локально — только для standalone (ACE-R02).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Callable, Literal, Optional, Protocol, runtime_checkable

# -- контракт 17: API Versioning ------------------------------------------------

CONTRACTS: dict[str, str] = {
    "commands": "1.0", "events": "1.1", "capabilities": "1.0",
    "permissions": "1.0", "agents": "1.0", "sandbox": "1.0",
    "workspaces": "1.0", "tasks": "1.0", "git": "1.1", "storage": "1.0",
    "identity": "1.0", "audit": "1.0", "network": "1.0", "plugins": "1.0",
    "ui": "1.0", "memory": "1.0",
}


@dataclass(frozen=True)
class ApiInfo:
    contracts: dict[str, str] = field(default_factory=lambda: dict(CONTRACTS))

    def supports(self, contract: str, spec: str) -> bool:
        """Проверка диапазона «>=1.0,<2» против таблицы версий."""
        actual = self.contracts.get(contract)
        if not actual:
            return False
        parts = [p.strip() for p in spec.split(",") if p.strip()]
        for part in parts:
            if part.startswith(">="):
                if _version_tuple(actual) < _version_tuple(part[2:]):
                    return False
            elif part.startswith("<"):
                if _version_tuple(actual) >= _version_tuple(part[1:]):
                    return False
            elif part.startswith("=="):
                if actual != part[2:]:
                    return False
            else:   # голая версия
                if actual != part:
                    return False
        return True


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(p) for p in value.split(".") if p.isdigit())


class ContractError(Exception):
    """Ошибка контракта: машинный код + сообщение без секретов (контракт 0.3)."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        self.code = code      # unsupported_contract|invalid_params|...
        self.message = message
        self.details = details or {}
        super().__init__(f"[{code}] {message}")


# -- контракт 0.3: CancelToken ---------------------------------------------------

class CancelToken:
    """Токен отмены: долгие операции проверяют его и останавливаются."""

    def __init__(self):
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @property
    def cancelled(self) -> bool:
        return self._cancelled


# -- контракт 1: Command Registry ------------------------------------------------

@dataclass(frozen=True)
class Command:
    id: str                        # ^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$; ace.*
    title: str
    handler: Callable[[dict | None], Any]
    description: str = ""
    params: dict = field(default_factory=dict)   # JSON Schema
    permissions: tuple[str, ...] = ()
    category: str = ""
    shortcut: str = ""
    cancellable: bool = False
    side_effects: bool = False


@runtime_checkable
class CommandRegistryPort(Protocol):
    def register(self, cmd: Command) -> Command: ...
    def unregister(self, id: str) -> None: ...
    def get(self, id: str) -> Command | None: ...
    def execute(self, id: str, params: dict | None = None,
                token: CancelToken | None = None) -> Any: ...
    def describe(self) -> list[dict]: ...


# -- контракт 2: Event Bus --------------------------------------------------------

@dataclass(frozen=True)
class HostEvent:
    name: str
    data: dict
    source: str = ""
    ts: float = 0.0
    id: str = ""
    correlation_id: str = ""
    schema: str = ""


@runtime_checkable
class EventBusPort(Protocol):
    def publish(self, name: str, data: dict | None = None, source: str = "",
                **envelope) -> HostEvent: ...
    def subscribe(self, pattern: str,
                  handler: Callable[[HostEvent], None]) -> Callable[[], None]: ...


# -- контракт 3: Capability Registry ------------------------------------------------

@dataclass(frozen=True)
class Capability:
    id: str                        # "inference.llamacpp.cpu", ...
    provider: str
    version: str
    status: Literal["research", "experimental", "tested", "production",
                    "unavailable"]
    requirements: tuple = ()
    reason: str = ""


@runtime_checkable
class CapabilityRegistryPort(Protocol):
    def declare(self, cap: Capability) -> None: ...
    def withdraw(self, cap_id: str, provider: str) -> None: ...
    def query(self, prefix: str, min_status: str = "tested") -> list[Capability]: ...


# -- контракт 4: Permission Manager ---------------------------------------------------

@dataclass(frozen=True)
class Grant:
    grant_id: str
    principal: str                 # "user", "service:ace", ...
    operations: tuple             # "inference.generate", "memory.write", ...
    resources: tuple               # "memory:user:<subject>", ...
    expires_at: str | None = None
    confirm: bool = True


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str
    grant_id: str = ""
    needs_confirmation: bool = False


@runtime_checkable
class PermissionManagerPort(Protocol):
    def check(self, principal: str, operation: str, resource: str) -> Decision: ...
    def authorize(self, principal: str, operation: str, resource: str, *,
                  correlation_id: str = "",
                  confirm: Callable[[str], bool] | None = None) -> Decision: ...
    def grants(self, principal: str) -> list[Grant]: ...


# -- контракт 5: Agent Manager (стиль «задание») ---------------------------------------

@dataclass(frozen=True)
class AgentJob:
    job_type: str                 # draft_spec | explain | ... | candidate_skill
    payload: dict
    workspace: str
    network: bool = False
    tools: tuple = ()
    budget: dict = field(default_factory=dict)
    expires_at: str = ""


@runtime_checkable
class AgentManagerPort(Protocol):
    def stop_all(self, reason: str) -> int: ...


# -- контракт 6: Sandbox Manager ---------------------------------------------------------

class IsolationLevel:
    NONE = "none"
    PROCESS = "process"
    NAMESPACE = "namespace"
    CONTAINER = "container"
    VM = "vm"


@dataclass(frozen=True)
class SandboxGuarantees:
    level: str
    fs_read: tuple
    fs_write: tuple
    network: bool
    env: tuple
    limits: dict


# -- контракт 8: Task Scheduler ------------------------------------------------------------

@dataclass(frozen=True)
class Budget:
    wall_seconds: float | None = None
    memory_mb: int | None = None
    cpu_share: float | None = None
    disk_mb: int | None = None


class Priority(IntEnum):
    INTERACTIVE = 0
    NORMAL = 1
    BACKGROUND = 2
    IDLE = 3


# -- контракт 12: Audit Service -------------------------------------------------------------

@dataclass(frozen=True)
class AuditRecord:
    id: str
    ts: str
    actor: str
    operation: str
    resource: str
    decision: Literal["allow", "deny", "done", "failed"]
    policy_version: str = ""
    correlation_id: str = ""
    metadata: dict = field(default_factory=dict)
    prev_hash: str = ""
    integrity: str = ""


@runtime_checkable
class AuditServicePort(Protocol):
    def append(self, record: AuditRecord) -> AuditRecord: ...
    def query(self, since: str = "", actor: str = "",
              limit: int = 500) -> list[AuditRecord]: ...
    def verify_chain(self, day: str | None = None) -> bool: ...


# -- контракт 10: Storage Service -------------------------------------------------------------

@runtime_checkable
class KeyValueStorePort(Protocol):
    def get(self, key: str, default: Any = None) -> Any: ...
    def set(self, key: str, value: Any) -> None: ...
    def all(self) -> dict: ...
    def clear(self) -> None: ...


@runtime_checkable
class StorageServicePort(Protocol):
    def data_dir(self, namespace: str) -> str: ...
    def settings(self, namespace: str) -> KeyValueStorePort: ...
    def write_atomic(self, path: str, data: bytes) -> None: ...
    def register_export(self, namespace: str, exporter: Callable[[], dict]) -> None: ...
    def register_eraser(self, namespace: str, eraser: Callable[[], None]) -> None: ...
    def backup_paths(self) -> list[str]: ...


# -- контракт 11: Identity Service --------------------------------------------------------------

@runtime_checkable
class IdentityServicePort(Protocol):
    def local_subject(self) -> str: ...
    def secret_get(self, key: str) -> str | None: ...
    def secret_set(self, key: str, value: str) -> None: ...
    def secret_delete(self, key: str) -> None: ...


# -- контракт 13: Network Service ----------------------------------------------------------------

@runtime_checkable
class NetworkServicePort(Protocol):
    def allowed(self, namespace: str, url: str) -> Decision: ...


# -- фасад HostServices (контракт 0.2) -------------------------------------------------------------

@dataclass(frozen=True)
class HostServices:
    api: ApiInfo
    commands: CommandRegistryPort
    events: EventBusPort
    capabilities: CapabilityRegistryPort | None
    permissions: PermissionManagerPort
    agents: AgentManagerPort | None
    sandbox: Any | None                     # SandboxManagerPort (6)
    workspaces: Any | None                  # WorkspaceManagerPort (7)
    tasks: Any | None                       # TaskSchedulerPort (8)
    git: Any | None                         # GitServicePort (9)
    storage: StorageServicePort
    identity: IdentityServicePort | None
    audit: AuditServicePort
    network: NetworkServicePort | None
    ui: Any | None                          # UiIntegrationPort (15)

    def require(self, name: str, min_version: str) -> None:
        """Проверить контракт; иначе ContractError unsupported_contract."""
        if not self.api.supports(name, min_version):
            raise ContractError(
                "unsupported_contract",
                f"Требуется контракт {name}>={min_version}, доступно "
                f"{self.api.contracts.get(name, 'отсутствует')}")
