# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""HostServices adapter — standalone local implementations of the 17 host
contracts (CT-AS-01..17) + contract harness.

Per the directive (§3.2): in standalone mode DKP-AS uses local implementations
of the necessary ports rather than creating a second OS core. Embedded mode
would take these from the host; this delivery only tests the contract
harness (PROVISIONAL), never installs into the real DKP-OS (§3.2, §26).

The harness exercises: missing/incompatible service, revoked grant during
execution, cancelled task, isolated storage, no duplicate registration,
read-only project, event delivery thread, profile path traversal. See
``docs/HOST_CONTRACT_MAPPING.md`` for the full table.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..util import SCHEMA_VERSION, safe_id, safe_join


HOST_API_VERSION = "1.0.0-draft"   # baseline host API; see HOST_BASELINE.json


class ContractError(Exception):
    pass


class IncompatibleService(ContractError):
    pass


class MissingService(ContractError):
    pass


class PermissionDenied(ContractError):
    pass


class GrantRevoked(PermissionDenied):
    pass


# --------------------------------------------------------------------------
# Grant
# --------------------------------------------------------------------------

@dataclass
class Grant:
    scope: str            # e.g. "file:read", "mic:record", "midi:access"
    target: str           # path or resource id
    granted_iso: str = ""
    expires_iso: str = ""
    revoked: bool = False

    def is_valid(self) -> bool:
        if self.revoked:
            return False
        if self.expires_iso and time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) > self.expires_iso:
            return False
        return True


# --------------------------------------------------------------------------
# Contract base
# --------------------------------------------------------------------------

class HostContract:
    CONTRACT_ID: str = ""
    NAME: str = ""

    def check_compatible(self, api_version: str) -> None:
        # accept the draft baseline; reject unknown majors
        if not api_version:
            raise IncompatibleService(f"{self.CONTRACT_ID}: empty api version")
        major = api_version.split(".")[0]
        if major not in ("1",):
            raise IncompatibleService(f"{self.CONTRACT_ID}: unsupported major {major}")


# 1. Command Registry
class CommandRegistryContract(HostContract):
    CONTRACT_ID = "CT-AS-01"
    NAME = "Command Registry"
    PREFIX = "audio."

    def __init__(self) -> None:
        self._commands: Dict[str, Dict[str, Any]] = {}

    def register(self, name: str, schema: Dict[str, Any], handler: Callable[..., Any],
                 undoable: bool = False, cost: str = "low") -> None:
        if not name.startswith(self.PREFIX):
            raise ContractError(f"command must start with {self.PREFIX}: {name}")
        if name in self._commands:
            raise ContractError(f"duplicate command registration: {name}")
        self._commands[name] = {"schema": schema, "handler": handler,
                                "undoable": undoable, "cost": cost}

    def invoke(self, name: str, caller: str, args: Dict[str, Any],
               permission_check: Optional[Callable[[str, Dict[str, Any]], bool]] = None) -> Any:
        if name not in self._commands:
            raise MissingService(f"unknown command: {name}")
        cmd = self._commands[name]
        if permission_check and not permission_check(caller, args):
            raise PermissionDenied(name)
        return cmd["handler"](**args)


# 2. Event Bus
@dataclass
class Event:
    schema: str
    payload: Dict[str, Any]
    event_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    correlation_id: str = ""
    ts: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


class EventBusContract(HostContract):
    CONTRACT_ID = "CT-AS-02"
    NAME = "Event Bus"
    SCHEMA_VERSION = "1.1"

    def __init__(self) -> None:
        self._subs: Dict[str, List[Callable[[Event], None]]] = {}
        self._rate_limits: Dict[str, int] = {}
        self._delivered_on_thread: Optional[threading.Thread] = None

    def subscribe(self, schema: str, cb: Callable[[Event], None]) -> None:
        self._subs.setdefault(schema, []).append(cb)

    def publish(self, schema: str, payload: Dict[str, Any], correlation_id: str = "") -> None:
        # never allow PCM in events; never publish from RT thread (offline-safe here)
        if "pcm" in payload or "audio" in payload and isinstance(payload.get("audio"), (bytes, bytearray)):
            raise ContractError("event bus rejects PCM payloads")
        ev = Event(schema=schema, payload=payload, correlation_id=correlation_id)
        self._delivered_on_thread = threading.current_thread()
        for cb in self._subs.get(schema, []):
            cb(ev)


# 3. Capability Registry
class CapabilityRegistryContract(HostContract):
    CONTRACT_ID = "CT-AS-03"
    NAME = "Capability Registry"

    def __init__(self) -> None:
        self._caps: Dict[str, Dict[str, Any]] = {}

    def declare(self, key: str, value: Dict[str, Any]) -> None:
        self._caps[key] = value

    def get(self, key: str) -> Dict[str, Any]:
        if key not in self._caps:
            raise MissingService(f"capability not declared: {key}")
        return self._caps[key]


# 4. Permission Manager
class PermissionManagerContract(HostContract):
    CONTRACT_ID = "CT-AS-04"
    NAME = "Permission Manager"

    def __init__(self) -> None:
        self._grants: List[Grant] = []

    def grant(self, scope: str, target: str, expires_iso: str = "") -> Grant:
        g = Grant(scope=scope, target=target, expires_iso=expires_iso,
                  granted_iso=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        self._grants.append(g)
        return g

    def revoke(self, scope: str, target: str) -> int:
        n = 0
        for g in self._grants:
            if g.scope == scope and g.target == target:
                g.revoked = True
                n += 1
        return n

    def check(self, scope: str, target: str) -> bool:
        for g in self._grants:
            if g.scope == scope and g.target == target and g.is_valid():
                return True
        return False

    def require(self, scope: str, target: str) -> None:
        if not self.check(scope, target):
            raise PermissionDenied(f"{scope}:{target}")


# 5. Agent Manager (gateway only; no direct model calls)
class AgentManagerContract(HostContract):
    CONTRACT_ID = "CT-AS-05"
    NAME = "Agent Manager"

    def __init__(self) -> None:
        self._gateway_available = True
        self._stopped = False

    def request(self, intent: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not self._gateway_available:
            raise MissingService("agent gateway unavailable")
        if self._stopped:
            raise ContractError("agent stopped")
        # never allow raw device/shell access
        if "shell" in payload or "raw_device" in payload:
            raise PermissionDenied("agent cannot access shell/raw device")
        return {"status": "provisional", "intent": intent}

    def stop_all(self) -> None:
        self._stopped = True


# 6. Sandbox Manager
class SandboxManagerContract(HostContract):
    CONTRACT_ID = "CT-AS-06"
    NAME = "Sandbox Manager"

    LEVELS = ("none", "process", "os")

    def __init__(self, level: str = "process") -> None:
        if level not in self.LEVELS:
            raise ContractError(f"bad sandbox level: {level}")
        self.level = level

    def can_execute_untrusted(self) -> bool:
        return self.level == "os"

    def require_untrusted_exec(self) -> None:
        if not self.can_execute_untrusted():
            raise PermissionDenied(f"sandbox level {self.level} insufficient for untrusted exec")


# 7. Workspace Manager
class WorkspaceManagerContract(HostContract):
    CONTRACT_ID = "CT-AS-07"
    NAME = "Workspace Manager"

    def __init__(self, root: str) -> None:
        self.root = os.path.realpath(root)
        os.makedirs(self.root, exist_ok=True)

    def resolve(self, rel: str) -> str:
        # traversal-safe resolve
        return safe_join(self.root, rel)

    def snapshot(self, name: str) -> str:
        sid = f"snap-{int(time.time_ns())}"
        return sid


# 8. Task Scheduler
@dataclass
class Task:
    task_id: str
    kind: str
    status: str = "pending"   # pending|running|done|cancelled|failed
    progress: float = 0.0
    budget_ms: int = 0
    result: Any = None
    cancel_cb: Optional[Callable[[], None]] = None


class TaskSchedulerContract(HostContract):
    CONTRACT_ID = "CT-AS-08"
    NAME = "Task Scheduler"

    def __init__(self) -> None:
        self._tasks: Dict[str, Task] = {}

    def submit(self, kind: str, fn: Callable[[], Any], budget_ms: int = 60000) -> Task:
        tid = f"task-{uuid.uuid4()}"
        t = Task(task_id=tid, kind=kind, budget_ms=budget_ms)
        self._tasks[tid] = t
        # synchronous execution (offline)
        t.status = "running"
        try:
            t.result = fn()
            t.status = "done"
        except Exception as e:
            t.result = repr(e)
            t.status = "failed"
        return t

    def cancel(self, task_id: str) -> bool:
        t = self._tasks.get(task_id)
        if t is None:
            return False
        if t.status in ("done", "failed"):
            return False
        t.status = "cancelled"
        if t.cancel_cb:
            t.cancel_cb()
        return True


# 9. Git Service (optional export only)
class GitServiceContract(HostContract):
    CONTRACT_ID = "CT-AS-09"
    NAME = "Git Service"

    def export_metadata(self, metadata: Dict[str, Any]) -> str:
        # never execute hooks; never put large media in git
        if "audio" in metadata and isinstance(metadata["audio"], (bytes, bytearray)):
            raise ContractError("git service refuses large media")
        return f"commit-provisional-{int(time.time_ns())}"


# 10. Storage Service
class StorageServiceContract(HostContract):
    CONTRACT_ID = "CT-AS-10"
    NAME = "Storage Service"

    def __init__(self, data_dir: str) -> None:
        self.data_dir = os.path.realpath(data_dir)
        os.makedirs(self.data_dir, exist_ok=True)

    def write(self, rel: str, data: bytes) -> str:
        path = safe_join(self.data_dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def read(self, rel: str) -> bytes:
        path = safe_join(self.data_dir, rel)
        with open(path, "rb") as f:
            return f.read()


# 11. Identity Service (opt-in only)
class IdentityServiceContract(HostContract):
    CONTRACT_ID = "CT-AS-11"
    NAME = "Identity Service"

    def __init__(self) -> None:
        self._consent = False

    def set_consent(self, yes: bool) -> None:
        self._consent = yes

    def author_metadata(self, name: str) -> Dict[str, Any]:
        if not self._consent:
            return {"author": None, "reason": "no_consent"}
        return {"author": name}


# 12. Audit Service (append-only)
class AuditServiceContract(HostContract):
    CONTRACT_ID = "CT-AS-12"
    NAME = "Audit Service"

    def __init__(self, log_path: str) -> None:
        self.log_path = log_path
        self._chain_prev = "0" * 64

    def record(self, action: str, details: Dict[str, Any], privileged: bool = False) -> str:
        # never log raw audio/midi content by default
        for k in ("pcm", "midi_bytes", "raw_audio"):
            if k in details:
                raise ContractError(f"audit refuses sensitive field: {k}")
        sha_input = f"{self._chain_prev}|{action}|{details}".encode()
        import hashlib
        sha = hashlib.sha256(sha_input).hexdigest()
        self._chain_prev = sha
        line = f"{sha} {action} {details}\n"
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(line)
        return sha

    def fail_closed(self, privileged: bool, ok: bool) -> None:
        if privileged and not ok:
            raise ContractError("audit fail-closed for privileged action")


# 13. Network Service (offline default)
class NetworkServiceContract(HostContract):
    CONTRACT_ID = "CT-AS-13"
    NAME = "Network Service"

    def __init__(self) -> None:
        self._enabled = False

    def enable(self) -> None:
        self._enabled = True

    def download(self, url: str, dest: str) -> str:
        if not self._enabled:
            raise PermissionDenied("network disabled by default")
        raise ContractError("network download not implemented in standalone")


# 14. Plugin Lifecycle
class PluginLifecycleContract(HostContract):
    CONTRACT_ID = "CT-AS-14"
    NAME = "Plugin Lifecycle"

    def __init__(self) -> None:
        self._active: Dict[str, bool] = {}

    def activate(self, plugin_id: str) -> None:
        if self._active.get(plugin_id):
            return  # idempotent
        self._active[plugin_id] = True

    def deactivate(self, plugin_id: str) -> None:
        self._active.pop(plugin_id, None)

    def is_active(self, plugin_id: str) -> bool:
        return self._active.get(plugin_id, False)


# 15. UI Integration (no monkeypatch)
class UIIntegrationContract(HostContract):
    CONTRACT_ID = "CT-AS-15"
    NAME = "UI Integration"

    def __init__(self) -> None:
        self.locale = "en"
        self.theme = "dark"

    def set_locale(self, loc: str) -> None:
        if loc not in ("en", "ru", "he"):
            raise ContractError(f"unsupported locale: {loc}")
        self.locale = loc


# 16. Memory & Skill Exchange
class MemoryExchangeContract(HostContract):
    CONTRACT_ID = "CT-AS-16"
    NAME = "Memory and Skill Exchange"

    def propose(self, kind: str, metadata: Dict[str, Any]) -> Dict[str, Any]:
        # never copy user material
        if "user_audio" in metadata or "user_project" in metadata:
            raise PermissionDenied("refuse to copy user material to exchange")
        return {"status": "proposed", "kind": kind}


# 17. API Versioning
class APIVersioningContract(HostContract):
    CONTRACT_ID = "CT-AS-17"
    NAME = "API Versioning"

    def negotiate(self, requested: str) -> str:
        if not requested:
            raise IncompatibleService("empty api version")
        major = requested.split(".")[0]
        if major != "1":
            raise IncompatibleService(f"unsupported major: {major}")
        return HOST_API_VERSION


# --------------------------------------------------------------------------
# Standalone HostServices — bundles all 17 contracts
# --------------------------------------------------------------------------

class StandaloneHostServices:
    """Local implementation of all host contracts for standalone mode."""

    def __init__(self, workspace_root: str, data_dir: str, audit_log: str) -> None:
        self.api_versioning = APIVersioningContract()
        self.command_registry = CommandRegistryContract()
        self.event_bus = EventBusContract()
        self.capability_registry = CapabilityRegistryContract()
        self.permissions = PermissionManagerContract()
        self.agent_manager = AgentManagerContract()
        self.sandbox = SandboxManagerContract(level="process")
        self.workspace = WorkspaceManagerContract(workspace_root)
        self.scheduler = TaskSchedulerContract()
        self.git = GitServiceContract()
        self.storage = StorageServiceContract(data_dir)
        self.identity = IdentityServiceContract()
        self.audit = AuditServiceContract(audit_log)
        self.network = NetworkServiceContract()
        self.plugins = PluginLifecycleContract()
        self.ui = UIIntegrationContract()
        self.memory = MemoryExchangeContract()
        self.contracts: Dict[str, HostContract] = {
            c.CONTRACT_ID: c for c in [
                self.command_registry, self.event_bus, self.capability_registry,
                self.permissions, self.agent_manager, self.sandbox, self.workspace,
                self.scheduler, self.git, self.storage, self.identity, self.audit,
                self.network, self.plugins, self.ui, self.memory, self.api_versioning,
            ]
        }

    def negotiate_api(self, requested: str) -> str:
        return self.api_versioning.negotiate(requested)


# --------------------------------------------------------------------------
# ACE port (AudioAssistantPort — local proposal, not a host contract)
# --------------------------------------------------------------------------

class AudioAssistantPort:
    """Local proposal surface for agent operations (§3.3). When ACE is
    unavailable, all methods return a typed error; nothing breaks."""

    def __init__(self, host: StandaloneHostServices) -> None:
        self.host = host
        self._available = False   # ACE unavailable by default in standalone

    def set_available(self, yes: bool) -> None:
        self._available = yes

    def _propose(self, intent: str, project_id: str, revision: int,
                 selection: Dict[str, Any], budget: Dict[str, Any],
                 permission_scope: str) -> Dict[str, Any]:
        if not self._available:
            return {"status": "error", "error": "ACE_UNAVAILABLE",
                    "intent": intent}
        # never send PCM/vocals/text/filenames/projects externally without consent
        for forbidden in ("pcm", "vocals", "lyrics", "filename", "project_blob"):
            if forbidden in selection:
                return {"status": "error", "error": "REFUSED_PAYLOAD",
                        "field": forbidden}
        return {"status": "proposal", "intent": intent, "project_id": project_id,
                "revision": revision, "diff": {}, "confidence": 0.0,
                "limitations": ["provisional"], "estimated_cost": budget}

    def analyze_selection(self, **kw) -> Dict[str, Any]:
        return self._propose("analyze_selection", **kw)

    def propose_edit(self, **kw) -> Dict[str, Any]:
        return self._propose("propose_edit", **kw)

    def suggest_mix(self, **kw) -> Dict[str, Any]:
        return self._propose("suggest_mix", **kw)

    def create_midi(self, **kw) -> Dict[str, Any]:
        return self._propose("create_midi", **kw)

    def propose_restoration(self, **kw) -> Dict[str, Any]:
        return self._propose("propose_restoration", **kw)

    def propose_routing(self, **kw) -> Dict[str, Any]:
        return self._propose("propose_routing", **kw)

    def explain_error(self, **kw) -> Dict[str, Any]:
        return self._propose("explain_error", **kw)

    def cancel(self) -> None:
        self.host.agent_manager.stop_all()


__all__ = [
    "HOST_API_VERSION", "ContractError", "IncompatibleService", "MissingService",
    "PermissionDenied", "GrantRevoked", "Grant", "HostContract",
    "CommandRegistryContract", "EventBusContract", "Event",
    "CapabilityRegistryContract", "PermissionManagerContract",
    "AgentManagerContract", "SandboxManagerContract", "WorkspaceManagerContract",
    "TaskSchedulerContract", "Task", "GitServiceContract", "StorageServiceContract",
    "IdentityServiceContract", "AuditServiceContract", "NetworkServiceContract",
    "PluginLifecycleContract", "UIIntegrationContract", "MemoryExchangeContract",
    "APIVersioningContract", "StandaloneHostServices", "AudioAssistantPort",
]
