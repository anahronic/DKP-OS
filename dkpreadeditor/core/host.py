# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Фасад ``HostServices``: службы хоста для подключаемого модуля или агентного сеанса
(DKP_CORE_CONTRACTS §0.2; S-21 §4, S-22 §2).

``HostServices`` — **не общий объект с доступом ко всему**. ``build_host_services`` собирает отдельный
экземпляр для каждого модуля:
* в него попадают только службы, объявленные в манифесте (``requires`` и совместимые ``optional``),
  остальные поля — ``None`` (CT-HST-001);
* каждый порт ограничен областью модуля: команды — только своё пространство имён и права,
  выданные пользователем; события — публикация только в своём пространстве; хранилище — только своё
  ``data_dir`` (CT-HST-002); задачи — только свои; рабочие области — только выданные; аудит —
  дописывание от имени модуля;
* права — гранты ``core/grants`` с ресурсом, сроком и отзывом: отзыв действует со следующего вызова
  (CT-HST-003);
* ``require(name, min_version)`` проверяет версию контракта до использования;
* ``PluginHandle.deactivate()`` снимает команды и подписки, отменяет задачи, отзывает гранты; после этого
  порты отвечают ``unavailable`` (CT-HST-004, CT-PLG-003).

Механики загрузки внешних пакетов здесь нет (Phase 7): модуль получает фасад из кода хоста.
Модуль не импортирует Qt.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

from .api import API, ApiInfo, ContractError, version_matches
from .commands import ALL_PERMISSIONS, Caller, Command, CommandRegistry

CONTRACT_VERSION = "1.5"
SERVICES = ("commands", "events", "capabilities", "permissions", "agents", "sandbox", "workspaces", "tasks", "git",
            "storage", "identity", "audit", "network", "ui", "signing")


class _Port:
    def __init__(self):
        self.closed = False

    def _alive(self):
        if self.closed:
            raise ContractError("unavailable", "модуль отключён")

    def close(self):
        self.closed = True


class ScopedCommands(_Port):
    """Порт ``commands``: регистрация только в своём пространстве имён, исполнение с правами модуля."""

    def __init__(self, registry: CommandRegistry, namespace: str, caller: Caller):
        super().__init__()
        self.registry, self.namespace, self.caller = registry, namespace, caller
        self.own: list[str] = []

    def register(self, cmd: Command) -> Command:
        self._alive()
        if not cmd.id.startswith(self.namespace + "."):
            raise ContractError("permission_denied", f"команда {cmd.id!r} вне пространства {self.namespace!r}")
        self.registry.register(cmd)
        self.own.append(cmd.id)
        return cmd

    def unregister(self, id: str) -> None:
        self._alive()
        if id not in self.own:
            raise ContractError("permission_denied", "чужая команда")
        self.registry.unregister(id)
        self.own.remove(id)

    def get(self, id: str):
        self._alive()
        return self.registry.get(id)

    def execute(self, id: str, params: dict | None = None, token=None, *, correlation_id: str = ""):
        self._alive()
        return self.registry.execute(id, params, caller=self.caller, token=token, correlation_id=correlation_id)

    def describe(self) -> list[dict]:
        self._alive()
        return self.registry.describe(self.caller)

    def close(self):
        for cid in list(self.own):
            self.registry.unregister(cid)
        self.own.clear()
        super().close()


class ScopedAudit(_Port):
    """Порт ``audit``: дописывание от имени модуля; чтение — только своих записей; изменить нельзя."""

    def __init__(self, audit, actor: str):
        super().__init__()
        self._audit, self.actor = audit, actor

    def record(self, operation: str, resource: str = "", decision: str = "done", **metadata):
        self._alive()
        return self._audit.record(self.actor, operation, resource, decision, **metadata)

    def query(self, since: str = "", limit: int = 500):
        self._alive()
        return self._audit.query(since=since, actor=self.actor, limit=limit)


class ScopedTasks(_Port):
    """Порт ``tasks``: задачи только от имени модуля; отмена и список — только своих. С версии 1.1 —
    служебные процессы модуля под управлением DKP OS (``start_process``)."""

    def __init__(self, scheduler, owner: str):
        super().__init__()
        self.scheduler, self.owner = scheduler, owner
        self.ids: list[str] = []
        self._procs: list = []
        self._lock = threading.Lock()

    def start_process(self, argv, *, title: str = "", ai: bool = False, cwd=None, env=None, stdout=None,
                      stderr=None, budget=None, low_priority: bool = False):
        """Служебный процесс модуля (контракт 8, 1.1; ACE-P01): запускает DKP OS — дерево процессов в объекте
        задания (Windows) или в своей группе, завершающейся вместе с DKP OS (POSIX); учёт в реестре процессов
        от имени модуля (виден в DKP OS; признак ``ai`` — для «Остановить всю ИИ-активность»; после аварии
        DKP OS процесс завершает восстановление). При отключении модуля его процессы завершаются. Чужие
        процессы порт не учитывает и не завершает. Возвращает ``ManagedProcess`` (``popen``, ``kill_tree``,
        ``close`` — убрать из учёта после завершения)."""
        self._alive()
        if isinstance(argv, (str, bytes)) or not argv:
            raise ContractError("invalid_params", "argv — непустой список аргументов")
        from .processes import ManagedProcess
        mp = ManagedProcess.start([str(a) for a in argv], cwd=cwd, env=env, stdout=stdout, stderr=stderr,
                                  budget=budget, owner=self.owner, title=title, ai=bool(ai),
                                  low_priority=low_priority, registry=self.scheduler.processes)
        with self._lock:
            self._procs = [p for p in self._procs if p.entry.id in self._known()] + [mp]
        return mp

    def _known(self) -> set:
        return {e.id for e in self.scheduler.processes.list() if e.owner == self.owner}

    def processes(self) -> list[dict]:
        """Учтённые служебные процессы модуля."""
        self._alive()
        return [e.describe() for e in self.scheduler.processes.list() if e.owner == self.owner]

    def submit(self, spec, work, **kw) -> str:
        self._alive()
        from .tasks import TaskSpec
        spec = TaskSpec(spec.kind, self.owner, spec.title, spec.budget, spec.priority, spec.correlation_id, spec.ai)
        tid = self.scheduler.submit(spec, work, **kw)
        self.ids.append(tid)
        return tid

    def cancel(self, task_id: str) -> bool:
        self._alive()
        return task_id in self.ids and self.scheduler.cancel(task_id)

    def status(self, task_id: str):
        self._alive()
        if task_id not in self.ids:
            raise ContractError("not_found", "задача не найдена")
        return self.scheduler.status(task_id)

    def list(self):
        self._alive()
        return self.scheduler.list(self.owner)

    def close(self):
        self.scheduler.cancel_where(lambda st: st.owner == self.owner)
        with self._lock:
            procs, self._procs = self._procs, []
        for mp in procs:                    # служебные процессы модуля — только запущенные через этот порт
            try:
                if mp.alive_tree():
                    mp.kill_tree(grace=1.0)
                mp.close()
            except Exception:
                pass
        super().close()


class ScopedWorkspaces(_Port):
    """Порт ``workspaces``: только выданные модулю рабочие области."""

    def __init__(self, manager, allowed):
        super().__init__()
        self.manager, self.allowed = manager, set(allowed)

    def _check(self, ws_id):
        self._alive()
        if ws_id not in self.allowed:
            raise ContractError("permission_denied", f"рабочая область {ws_id!r} не выдана модулю")

    def get(self, ws_id):
        self._check(ws_id)
        return self.manager.get(ws_id)

    def list(self):
        self._alive()
        return [w for w in self.manager.list() if w.id in self.allowed]

    def resolve(self, ws_id, rel="."):
        self._check(ws_id)
        return self.manager.resolve(ws_id, rel)

    def snapshot(self, ws_id, label=""):
        self._check(ws_id)
        return self.manager.snapshot(ws_id, label)

    def changes(self, ws_id, snapshot_id):
        self._check(ws_id)
        return self.manager.changes(ws_id, snapshot_id)

    def restore(self, ws_id, snapshot_id, paths=None):
        self._check(ws_id)
        return self.manager.restore(ws_id, snapshot_id, paths)


class ScopedGit(_Port):
    """Порт ``git``: репозитории только внутри выданных рабочих областей, хуки выключены."""

    def __init__(self, workspaces: ScopedWorkspaces):
        super().__init__()
        self.workspaces = workspaces

    def open(self, ws_id: str):
        self._alive()
        from .git import GitRepo
        return GitRepo(self.workspaces.resolve(ws_id), hooks=False)


@dataclass(frozen=True)
class HostServices:
    api: ApiInfo
    module_id: str = ""
    commands: Any = None
    events: Any = None
    capabilities: Any = None
    permissions: Any = None
    agents: Any = None
    sandbox: Any = None
    workspaces: Any = None
    tasks: Any = None
    git: Any = None
    storage: Any = None
    identity: Any = None
    audit: Any = None
    network: Any = None
    ui: Any = None
    signing: Any = None

    def require(self, name: str, min_version: str) -> Any:
        """Служба, если она выдана модулю и её версия не ниже ``min_version``; иначе ``unsupported_contract``."""
        svc = getattr(self, name, None) if name in SERVICES else None
        if svc is None or not self.api.supports(name, f">={min_version}"):
            raise ContractError("unsupported_contract", f"служба {name} >= {min_version} недоступна модулю")
        if getattr(svc, "closed", False):
            raise ContractError("unavailable", "модуль отключён")
        return svc


@dataclass
class PluginHandle:
    module_id: str
    services: HostServices
    principal: str
    ports: list = field(default_factory=list)
    permissions_manager: Any = None
    active: bool = True

    def deactivate(self) -> None:
        """Снять всё зарегистрированное модулем и отозвать его права (CT-PLG-003)."""
        if not self.active:
            return
        self.active = False
        for port in self.ports:
            try:
                port.close()
            except Exception:
                pass
        if self.permissions_manager is not None:
            self.permissions_manager.revoke_where(lambda g: g.principal == self.principal, reason="deactivate",
                                                  by="host")


def build_host_services(manifest: dict, *, registry=None, bus=None, storage=None, permissions=None, audit=None,
                        tasks=None, workspaces=None, workspace_ids=(), granted=(), api: ApiInfo | None = None,
                        secrets=None, sandbox=None, ui=None, signing=None, code_root=None) -> PluginHandle:
    """Собрать фасад для модуля по его манифесту. ``granted`` — права из ``manifest.permissions``,
    одобренные пользователем; ``workspace_ids`` — выданные рабочие области; ``secrets`` — хранилище секретов
    (порт ``identity``: только секреты своего пространства и только при одобренном ``secret.read``);
    ``sandbox`` — Sandbox Manager (порт ``sandbox``: только при одобренном ``sandbox.run:<уровень>``, запуск не ниже
    этого уровня, ввод и результаты — только в каталогах модуля); ``ui`` — фабрика порта интерфейса
    ``ui(module_id)`` (контракт 15: панели модуля в окне хоста); ``signing`` — список доверенных издателей
    ``TrustStore`` (порт ``signing``: проверка подписи пакетов любым модулем, подпись своим ключом — при
    одобренном ``signing.sign``, ключ — в Secret Store в пространстве модуля)."""
    api = api or API
    mid = manifest["id"]
    principal = f"plugin:{mid}"
    ns = manifest.get("namespaces", {})
    wanted = dict(manifest.get("optional", {}))
    wanted.update(manifest["requires"]["dkp_api"])

    def allowed(name):
        spec = wanted.get(name)
        have = api.version(name)
        return spec is not None and have is not None and version_matches(have, spec)

    ports, svc = [], {}
    approved = [p for p in granted if p in manifest.get("permissions", [])]
    if allowed("commands") and registry is not None and ns.get("commands"):
        perms = frozenset(p.split(".", 1)[1].split(":", 1)[0] for p in approved if p.startswith("command."))
        svc["commands"] = ScopedCommands(registry, ns["commands"],
                                         Caller("plugin", mid, permissions=perms & ALL_PERMISSIONS))
    if allowed("events") and bus is not None and ns.get("events"):
        svc["events"] = bus.scoped((ns["events"],), source=mid)
    if allowed("storage") and storage is not None and ns.get("data"):
        svc["storage"] = storage.scoped(ns["data"])
    if allowed("permissions") and permissions is not None:
        svc["permissions"] = permissions.scoped(principal)
        # одобренные пользователем права манифеста — гранты модуля (``операция.действие[:ресурс]``; без ресурса —
        # любой ресурс этой операции в пространстве модуля). Отзываются в PluginHandle.deactivate()
        for perm in approved:
            op, _, res = perm.partition(":")
            permissions.grant(principal, [op], [res or "*"], confirm=False, issued_by="user",
                              note=f"одобрено при включении модуля {mid}")
    if allowed("audit") and audit is not None:
        svc["audit"] = ScopedAudit(audit, principal)
    if allowed("tasks") and tasks is not None:
        svc["tasks"] = ScopedTasks(tasks, principal)
    if allowed("workspaces") and workspaces is not None:
        svc["workspaces"] = ScopedWorkspaces(workspaces, workspace_ids)
        if allowed("git"):
            svc["git"] = ScopedGit(svc["workspaces"])
    if (allowed("identity") and secrets is not None and ns.get("data")
            and any(p.split(":", 1)[0] in ("secret.read", "secret.write") for p in approved)):
        port = secrets.scoped(ns["data"])
        port.actor = principal
        svc["identity"] = port
    levels = [p.split(":", 1)[1] for p in approved if p.startswith("sandbox.run:")]
    if allowed("sandbox") and sandbox is not None and levels:
        from .sandbox import LEVELS, ScopedSandbox
        known = [lv for lv in levels if lv in LEVELS]
        if known:
            roots = []
            if "storage" in svc:
                roots.append(svc["storage"].data_dir())
            if workspaces is not None:
                for ws_id in workspace_ids:
                    try:
                        roots.append(str(workspaces.resolve(ws_id)))
                    except Exception:
                        pass
            weakest = min(known, key=LEVELS.index)     # одобренный пользователем нижний уровень
            svc["sandbox"] = ScopedSandbox(sandbox, principal, min_level=weakest, allowed_roots=tuple(roots),
                                           code_roots=(code_root,) if code_root else ())
    if allowed("ui") and ui is not None:
        svc["ui"] = ui(mid)
    if allowed("signing") and signing is not None:
        from .signing import ScopedSigning
        svc["signing"] = ScopedSigning(signing, principal, permissions=permissions, secrets=secrets,
                                       namespace=ns.get("data", ""), audit=audit)
    ports = list(svc.values())
    services = HostServices(api=api, module_id=mid, **svc)
    return PluginHandle(mid, services, principal, ports, permissions)
