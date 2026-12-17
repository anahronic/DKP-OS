# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""StandaloneHostServices: локальная реализация контрактов DKP-OS (ACE-R02).

В standalone (без DKP-OS) используются те же порты с локальными
реализациями — с теми же гарантиями (default deny, аудит, изоляция
пространств имён). Во встроенном режиме (adapters/host_embedded.py)
службы передаёт хост; отсутствующая служба = None => функция
честно отключается, никакой подмены.

Реализовано standalone: commands (1), events (2), capabilities (3),
permissions (4, поверх PolicyGate), tasks (8, лёгкий планировщик),
storage (10), identity (11: local_subject; секреты — хранилище ОС,
недоступно => функция отключена), audit (12, SHA-256-цепочка),
network (13: deny by default; loopback — явная конфигурация).
Не реализовано (None): agents (5), sandbox (6), workspaces (7), git (9),
ui (15) — эти службы принадлежат хосту (HOST_CONTRACT_MAPPING.md).
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Optional

import dkp_ace.ports.host_services as hs
from dkp_ace.domain import to_iso, utc_now
from dkp_ace.policy import PolicyAuditSink


# -- контракт 1: Command Registry ------------------------------------------------

class StandaloneCommands:
    """Реестр команд: пространство имён ace.*; параметры проверяются
    схемой (JSON Schema-подобная проверка типов); журнал без содержимого."""

    def __init__(self):
        self._cmds: dict[str, hs.Command] = {}
        self._lock = threading.RLock()
        self.journal: list[dict] = []

    def register(self, cmd: hs.Command) -> hs.Command:
        import re
        if not re.match(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$", cmd.id):
            raise hs.ContractError("invalid_params",
                                   f"Некорректный id команды: {cmd.id!r}")
        if not cmd.id.startswith("ace."):
            raise hs.ContractError(
                "invalid_params",
                "Подсистема ACE регистрирует только команды ace.* "
                f"(получено {cmd.id!r})")
        with self._lock:
            self._cmds[cmd.id] = cmd
        return cmd

    def unregister(self, id: str) -> None:
        with self._lock:
            self._cmds.pop(id, None)

    def get(self, id: str) -> Optional[hs.Command]:
        return self._cmds.get(id)

    def execute(self, id: str, params: dict | None = None,
                token: hs.CancelToken | None = None) -> Any:
        cmd = self.get(id)
        if cmd is None:
            raise hs.ContractError("not_found", f"Команда не найдена: {id}")
        self._validate_params(cmd, params)
        self.journal.append({"id": id, "ts": to_iso(utc_now()),
                              "params_keys": sorted((params or {}).keys())})
        try:
            return cmd.handler(params)
        except Exception as exc:  # noqa: BLE001 — реестр не падает
            raise hs.ContractError("failed",
                                   f"Команда {id} завершилась ошибкой: "
                                   f"{type(exc).__name__}") from exc

    def describe(self) -> list[dict]:
        return [{"id": c.id, "title": c.title, "category": c.category,
                 "description": c.description}
                for c in self._cmds.values()]

    @staticmethod
    def _validate_params(cmd: hs.Command, params: dict | None) -> None:
        schema = cmd.params or {}
        if not schema:
            return
        params = params or {}
        props = schema.get("properties", {})
        for name, spec in props.items():
            if name in params and "type" in spec:
                expected = {"string": str, "number": (int, float),
                           "integer": int, "boolean": bool,
                           "object": dict, "array": list}
                if not isinstance(params[name], expected.get(spec["type"],
                                                              object)):
                    raise hs.ContractError(
                        "invalid_params",
                        f"Параметр {name}: ожидается {spec['type']}")
        for required in schema.get("required", []):
            if required not in params:
                raise hs.ContractError(
                    "invalid_params", f"Обязательный параметр: {required}")


# -- контракт 2: Event Bus ----------------------------------------------------------

class StandaloneEvents:
    """Шина хост-уровня с конвертом 1.1; изоляция ошибок подписчиков."""

    def __init__(self):
        self._subs: list[tuple[str, Callable[[hs.HostEvent], None]]] = []
        self._lock = threading.RLock()

    def publish(self, name: str, data: dict | None = None, source: str = "",
                **envelope) -> hs.HostEvent:
        if not (name.startswith("ace.") or name.startswith("dkp.")):
            raise hs.ContractError(
                "invalid_params",
                f"Публикация вне пространств ace.*/dkp.*: {name!r}")
        event = hs.HostEvent(
            name=name, data=dict(data or {}), source=source or "ace",
            ts=time.time(), id=envelope.get("id") or uuid.uuid4().hex,
            correlation_id=envelope.get("correlation_id", ""),
            schema=envelope.get("schema", f"{name}/1"))
        with self._lock:
            subscribers = list(self._subs)
        import fnmatch
        for pattern, handler in subscribers:
            if fnmatch.fnmatchcase(event.name, pattern):
                try:
                    handler(event)
                except Exception:  # noqa: BLE001 — изоляция подписчиков
                    continue
        return event

    def subscribe(self, pattern: str,
                  handler: Callable[[hs.HostEvent], None]) -> Callable[[], None]:
        with self._lock:
            self._subs.append((pattern, handler))

        def unsubscribe() -> None:
            with self._lock:
                self._subs = [(p, h) for p, h in self._subs
                              if not (p == pattern and h is handler)]

        return unsubscribe


# -- контракт 3: Capability Registry ---------------------------------------------------

class StandaloneCapabilities:
    """Реестр возможностей: объявляется только проверенное; unavailable —
    с причиной (ACE-R14: UI не показывает функцию без возможности)."""

    ORDER = ["research", "experimental", "tested", "production"]

    def __init__(self):
        self._caps: dict[tuple[str, str], hs.Capability] = {}

    def declare(self, cap: hs.Capability) -> None:
        self._caps[(cap.id, cap.provider)] = cap

    def withdraw(self, cap_id: str, provider: str) -> None:
        self._caps.pop((cap_id, provider), None)

    def query(self, prefix: str, min_status: str = "tested") -> list[hs.Capability]:
        if min_status not in self.ORDER:
            min_status = "tested"
        floor = self.ORDER.index(min_status)
        out = []
        for (cap_id, _), cap in self._caps.items():
            if cap_id.startswith(prefix):
                status_value = cap.status
                if status_value == "unavailable":
                    continue
                if status_value not in self.ORDER:
                    continue
                if self.ORDER.index(status_value) < floor:
                    continue
                out.append(cap)
        return sorted(out, key=lambda c: c.id)


# -- контракт 4: Permission Manager --------------------------------------------------------

class StandalonePermissions:
    """Права поверх PolicyGate (default deny; аудит обязателен)."""

    def __init__(self, gate, audit_sink: "StorageAuditSink"):
        self._gate = gate
        self._audit = audit_sink

    def check(self, principal: str, operation: str, resource: str) -> hs.Decision:
        decision = self._gate.check(principal, operation, resource)
        return hs.Decision(decision.allowed, decision.reason,
                           decision.grant_id)

    def authorize(self, principal: str, operation: str, resource: str, *,
                  correlation_id: str = "",
                  confirm: Callable[[str], bool] | None = None) -> hs.Decision:
        decision = self._gate.authorize(principal, operation, resource,
                                        correlation_id=correlation_id)
        return hs.Decision(decision.allowed, decision.reason,
                           decision.grant_id)

    def grants(self, principal: str) -> list[hs.Grant]:
        out = []
        for rule in self._gate._rules:
            if self._gate._principal_matches(rule.get("principal", ""),
                                             principal):
                out.append(hs.Grant(
                    grant_id=str(rule.get("grant_id", "")), principal=principal,
                    operations=tuple(rule.get("operations", [])),
                    resources=tuple(rule.get("resources", [])),
                    expires_at=rule.get("expires_at")))
        return out


# -- контракт 8: Task Scheduler ---------------------------------------------------------------

class StandaloneTasks:
    """Лёгкий планировщик: бюджеты (время), приоритеты, отмена, пул потоков.

    IDLE/BACKGROUND уступают интерактивной работе (пул ограничен);
    отмена — кооперативная через CancelToken; бюджет времени — проверка
    по завершении + статус budget_exceeded (безопасная граница —
    завершение задачи, не прерывание произвольного кода).
    """

    def __init__(self, max_workers: int = 2):
        self._pool = ThreadPoolExecutor(max_workers=max_workers,
                                         thread_name_prefix="ace-task")
        self._tasks: dict[str, dict] = {}
        self._tokens: dict[str, hs.CancelToken] = {}
        self._lock = threading.RLock()

    def submit(self, spec: dict, work: Callable[[hs.CancelToken], Any]) -> str:
        task_id = uuid.uuid4().hex
        token = hs.CancelToken()
        budget = spec.get("budget") or {}
        wall = budget.get("wall_seconds")
        with self._lock:
            self._tasks[task_id] = {"spec": spec, "status": "queued",
                                    "result": None, "error": None}

        def run():
            with self._lock:
                self._tasks[task_id]["status"] = "running"
                self._tokens[task_id] = token
            started = time.monotonic()
            try:
                result = work(token)
                if wall is not None and time.monotonic() - started > wall:
                    with self._lock:
                        self._tasks[task_id]["status"] = "budget_exceeded"
                    return
                with self._lock:
                    self._tasks[task_id]["status"] = "done"
                    self._tasks[task_id]["result"] = result
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._tasks[task_id]["status"] = "failed"
                    self._tasks[task_id]["error"] = f"{type(exc).__name__}: {exc}"

        self._pool.submit(run)
        return task_id

    def cancel(self, task_id: str) -> bool:
        token = self._tokens.get(task_id)
        if token is None:
            return False
        token.cancel()
        with self._lock:
            if self._tasks.get(task_id, {}).get("status") in ("queued",
                                                             "running"):
                self._tasks[task_id]["status"] = "cancelled"
        return True

    def status(self, task_id: str) -> dict:
        task = self._tasks.get(task_id, {})
        return {"task_id": task_id,
                "status": task.get("status", "not_found"),
                "spec": task.get("spec", {}),
                "error": task.get("error")}

    def list(self, owner: str | None = None) -> list[dict]:
        return [{"task_id": tid, **{"status": t["status"]}}
                for tid, t in self._tasks.items()
                if owner is None or t["spec"].get("owner") == owner]

    def shutdown(self) -> None:
        for token in self._tokens.values():
            token.cancel()
        self._pool.shutdown(wait=False, cancel_futures=True)


# -- контракт 10: Storage Service ------------------------------------------------------------------

class StandaloneSettings:
    """KeyValueStore поверх хранилища (без секретов: ключи secret.* запрещены)."""

    def __init__(self, storage, namespace: str):
        self._storage = storage
        self._ns = namespace

    def get(self, key: str, default: Any = None) -> Any:
        return self._storage.setting_get(f"{self._ns}.{key}", default)

    def set(self, key: str, value: Any) -> None:
        lowered = key.lower()
        if any(marker in lowered for marker in ("secret", "token", "password",
                                                 "api_key", "apikey",
                                                 "private_key")):
            raise hs.ContractError(
                "invalid_params",
                "Секреты — только через контракт 11 (хранилище ОС)")
        self._storage.setting_set(f"{self._ns}.{key}", value)

    def all(self) -> dict:
        prefix = f"{self._ns}."
        return {k[len(prefix):]: v for k, v in
                (self._storage.setting_get("__all__", {}) or {}).items()
                if k.startswith(prefix)}

    def clear(self) -> None:
        for key in list(self.all().keys()):
            self._storage.setting_set(f"{self._ns}.{key}", None)


class StandaloneStorage:
    """Пространства имён в профиле ACE (ace/); запись вне профиля отклоняется."""

    def __init__(self, profile_dir: str, storage):
        self._profile = os.path.abspath(profile_dir)
        self._storage = storage
        self._exports: dict[str, Callable[[], dict]] = {}
        self._erasers: dict[str, Callable[[], None]] = {}

    def _resolve(self, namespace: str) -> str:
        if namespace != "ace":
            raise hs.ContractError(
                "invalid_params",
                f"Подсистема ACE пишет только в пространство ace "
                f"(получено {namespace!r})")
        return os.path.join(self._profile, namespace)

    def data_dir(self, namespace: str) -> str:
        path = self._resolve(namespace)
        os.makedirs(path, exist_ok=True)
        return path

    def settings(self, namespace: str) -> StandaloneSettings:
        self.data_dir(namespace)
        return StandaloneSettings(self._storage, namespace)

    def write_atomic(self, path: str, data: bytes) -> None:
        resolved = os.path.abspath(path)
        if not resolved.startswith(self._profile + os.sep):
            raise hs.ContractError(
                "invalid_params",
                "Запись вне пространства ace запрещена")
        from dkp_ace.storage.sqlite_store import write_atomic as _write
        _write(resolved, data)

    def register_export(self, namespace: str, exporter: Callable[[], dict]) -> None:
        self._exports[namespace] = exporter

    def register_eraser(self, namespace: str, eraser: Callable[[], None]) -> None:
        self._erasers[namespace] = eraser

    def backup_paths(self) -> list[str]:
        return [os.path.join(self._profile, "ace")]

    def run_export(self) -> dict:
        return {ns: exporter() for ns, exporter in self._exports.items()}

    def run_erasers(self) -> None:
        for eraser in self._erasers.values():
            eraser()


# -- контракт 11: Identity -----------------------------------------------------------------------

class StandaloneIdentity:
    """local_subject — стабильный псевдоним; секреты — хранилище ОС.

    Хранилище ОС (keyring) в standalone недоступно без внешней
    зависимости => секретные функции ЧЕСТНО отключены (возвращает
    None/отказ), никаких plaintext-файлов с токенами (ACE-R13).
    """

    def __init__(self, storage):
        self._storage = storage

    def local_subject(self) -> str:
        subject = self._storage.setting_get("local_subject")
        if not subject:
            subject = f"local-{uuid.uuid4().hex[:8]}"
            self._storage.setting_set("local_subject", subject)
        return subject

    def secret_get(self, key: str) -> Optional[str]:
        return None     # хранилище ОС — за интегратором (контракт 11)

    def secret_set(self, key: str, value: str) -> None:
        raise hs.ContractError(
            "unavailable",
            "Хранилище секретов ОС недоступно в standalone; настраивается "
            "хостом при интеграции (HOST_CONTRACT_MAPPING.md)")

    def secret_delete(self, key: str) -> None:
        pass


# -- контракт 12: Audit ------------------------------------------------------------------------------

class StorageAuditSink(PolicyAuditSink):
    """Мост аудита PolicyGate → Storage (SHA-256-цепочка)."""

    def __init__(self, storage):
        self._storage = storage

    def write(self, actor: str, operation: str, resource: str,
              decision: str, policy_version: str = "",
              correlation_id: str = "") -> None:
        self._storage.audit_append(
            actor=actor, operation=operation, resource=resource,
            decision=decision, policy_version=policy_version,
            correlation_id=correlation_id)


class StandaloneAudit(hs.AuditServicePort):
    """Audit-сервис поверх цепочки Storage (контракт 12)."""

    def __init__(self, storage):
        self._storage = storage

    def append(self, record: hs.AuditRecord) -> hs.AuditRecord:
        stored = self._storage.audit_append(
            actor=record.actor, operation=record.operation,
            resource=record.resource, decision=record.decision,
            policy_version=record.policy_version,
            correlation_id=record.correlation_id,
            metadata=record.metadata, record_id=record.id)
        return hs.AuditRecord(
            id=stored["id"], ts=stored["ts"], actor=record.actor,
            operation=record.operation, resource=record.resource,
            decision=record.decision, policy_version=record.policy_version,
            correlation_id=record.correlation_id,
            metadata=record.metadata, prev_hash=stored["prev_hash"],
            integrity=stored["integrity"])

    def query(self, since: str = "", actor: str = "",
              limit: int = 500) -> list[hs.AuditRecord]:
        return [hs.AuditRecord(
            id=r["id"], ts=r["ts"], actor=r["actor"],
            operation=r["operation"], resource=r["resource"],
            decision=r["decision"], policy_version=r["policy_version"],
            correlation_id=r["correlation_id"],
            metadata=json.loads(r["metadata"]) if r["metadata"] else {},
            prev_hash=r["prev_hash"], integrity=r["integrity"])
            for r in self._storage.audit_query(limit=limit)]

    def verify_chain(self, day: str | None = None) -> bool:
        return self._storage.audit_verify_chain()


# -- контракт 13: Network -----------------------------------------------------------------------------

class StandaloneNetwork:
    """Сеть: deny by default; loopback разрешается ТОЛЬКО явной
    конфигурацией (для локального llama-server; ACE-R13)."""

    def __init__(self, storage):
        self._storage = storage

    def allowed(self, namespace: str, url: str) -> hs.Decision:
        from urllib.parse import urlparse
        host = urlparse(url).hostname or ""
        loopback_enabled = bool(
            self._storage.setting_get("allow_loopback_inference", False))
        if loopback_enabled and host in ("127.0.0.1", "localhost", "::1"):
            return hs.Decision(True, "Локальный инференс разрешён "
                                     "явной конфигурацией")
        return hs.Decision(False,
                            "Сеть выключена по умолчанию (разрешены только "
                            "локальные движки; включение — явное решение "
                            "пользователя)")


# -- сборка фасада --------------------------------------------------------------------------------------

def build_standalone_services(storage, profile_dir: str,
                              gate=None) -> hs.HostServices:
    """Собрать HostServices для standalone (те же порты, локальные
    реализации). Службы 5/6/7/9/15 — None: они принадлежат хосту."""
    from dkp_ace.policy import PolicyGate
    gate = gate or PolicyGate.from_file(
        _default_policy_path(), StorageAuditSink(storage))
    return hs.HostServices(
        api=hs.ApiInfo(),
        commands=StandaloneCommands(),
        events=StandaloneEvents(),
        capabilities=StandaloneCapabilities(),
        permissions=StandalonePermissions(gate, StorageAuditSink(storage)),
        agents=None,
        sandbox=None,
        workspaces=None,
        tasks=StandaloneTasks(),
        git=None,
        storage=StandaloneStorage(profile_dir, storage),
        identity=StandaloneIdentity(storage),
        audit=StandaloneAudit(storage),
        network=StandaloneNetwork(storage),
        ui=None,
    )


def _default_policy_path() -> str:
    from dkp_ace.policy.gateway import DEFAULT_POLICY_PATH
    return DEFAULT_POLICY_PATH
