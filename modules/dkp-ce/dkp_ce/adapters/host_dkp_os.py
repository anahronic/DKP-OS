# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-CE как встроенный модуль DKP OS (S-25 §7, 2P; ADR-0019).

Инфраструктура CE заменяется общими службами DKP OS:

* **права** — Permission Manager хоста (``HostPolicyGate``): действие разрешено, только если его разрешают и
  хост (гранты, одобренные пользователем при включении модуля), и политика CE (она может лишь сужать);
  нет порта прав — отказ;
* **аудит** — решения пишутся и в журнал CE, и в журнал хоста (``audit.record``; актора ставит хост); отказ
  журнала хоста — отказ действия (fail-closed);
* **песочница** — Sandbox Manager DKP OS, уровень «изолированная среда» (``DkpOsSandbox``) вместо
  собственных бэкендов CE (``unshare -n``, ``bwrap --ro-bind / /`` — CE-F01…F04, F09): нет файлов
  пользователя, сети, хранилища секретов; уровень не понижается;
* **события** — внутренние события CE уходят в шину хоста с префиксом ``ce.``;
* **данные** — профиль CE в пространстве данных модуля (``storage.data_dir()``);
* **интерфейс** — окно CE панелью главного окна, язык хоста.
"""
from __future__ import annotations

import os
import shlex
import sys
import time
from typing import Any, Callable, Optional

from dkp_ce.domain.errors import DomainErrorCode, Error
from dkp_ce.ports import SandboxRunRequest, SandboxRunResult

_ACTIVE: dict = {}


# ---------------------------------------------------------------------- права и аудит
def host_operation(operation: str) -> str:
    """Имя операции CE в формате прав хоста «операция.действие»: ``hub.review.decide`` → ``hub.review_decide``."""
    head, _, rest = operation.partition(".")
    return f"{head}.{rest.replace('.', '_')}" if rest else operation


class HostPolicyGate:
    """Обёртка ``PolicyGate`` CE: хост + локальная политика (только сужение) + аудит хоста."""

    def __init__(self, local, host_permissions, host_audit):
        self._local, self._perms, self._audit = local, host_permissions, host_audit

    def __getattr__(self, name):          # version, policy_sha256, audit, reload — у локальной политики
        return getattr(self._local, name)

    def _host(self, operation: str, resource: str):
        if self._perms is None:
            return False, "Permission Manager хоста недоступен"
        try:
            d = self._perms.check(host_operation(operation), resource)
        except Exception as exc:  # noqa: BLE001 — сбой проверки = отказ
            return False, f"проверка прав хоста не удалась: {type(exc).__name__}"
        return bool(d.allowed), d.reason

    def _record(self, actor, operation: str, resource: str, decision: str, correlation_id: str):
        if self._audit is None:
            raise Error(DomainErrorCode.POLICY_DENIED, "журнал аудита хоста недоступен — действие закрыто")
        try:
            self._audit.record(operation, resource, decision, correlation_id=correlation_id,
                               ce_actor=getattr(actor, "id", str(actor)), policy_version=self._local.version)
        except Exception as exc:  # noqa: BLE001 — отказ журнала = отказ действия (fail-closed)
            raise Error(DomainErrorCode.POLICY_DENIED,
                        f"журнал аудита хоста недоступен — действие закрыто: {type(exc).__name__}") from None

    def authorize(self, actor, operation: str, resource: str = "*", correlation_id: str = ""):
        ok, reason = self._host(operation, resource)
        if not ok:
            try:
                self._record(actor, operation, resource, "deny", correlation_id)
            finally:
                pass
            raise Error(DomainErrorCode.POLICY_DENIED, f"Запрещено хостом: {operation} над {resource}: {reason}",
                        details={"reason": reason})
        decision = self._local.authorize(actor, operation, resource, correlation_id)   # сужение + журнал CE
        self._record(actor, operation, resource, "allow", correlation_id)
        return decision

    def check(self, actor, operation: str, resource: str = "*", correlation_id: str = ""):
        local = self._local.check(actor, operation, resource, correlation_id)
        if not local.allowed:
            return local
        ok, reason = self._host(operation, resource)
        if ok:
            return local
        return type(local)(False, local.policy_version, f"хост: {reason}")


# ---------------------------------------------------------------------- песочница DKP OS
class _Token:
    def __init__(self, on_cancel):
        self._fn = on_cancel

    @property
    def cancelled(self) -> bool:
        try:
            return bool(self._fn and self._fn())
        except Exception:  # noqa: BLE001
            return False


class HostTaskExecutor:
    """Фоновые операции CE в DKP OS — задачи общего планировщика DKP OS (S-25 §9, сценарий E): видны в панели
    задач от имени ``plugin:dkp-ce``, подчиняются пределам планировщика, отменяются и с экрана CE, и из DKP OS
    (токен отмены задачи передаётся работе). Порт ``tasks`` — только свои задачи."""

    OWNER = "plugin:dkp-ce"
    TITLES = {"tests": "DKP-CE: проверка вклада в изолированной среде"}
    FINAL = ("done", "failed", "cancelled", "budget_exceeded")

    def __init__(self, tasks_port):
        self._tasks = tasks_port

    def submit(self, name: str, work: Callable[[Any], Any],
               on_finished: Optional[Callable[[str], None]] = None) -> str:
        from dkpreadeditor.core.tasks import TaskSpec
        spec = TaskSpec(kind=f"ce.{name}", owner=self.OWNER, title=self.TITLES.get(name, f"DKP-CE: {name}"))
        done = (lambda status, _result: on_finished(status.state)) if on_finished else None
        return self._tasks.submit(spec, lambda tctx: work(tctx.token), on_done=done)

    def cancel(self, task_id: str) -> bool:
        return bool(self._tasks.cancel(task_id))

    def wait(self, task_id: str, timeout: float) -> bool:
        end = time.monotonic() + max(0.0, timeout)
        while True:
            if self._tasks.status(task_id).state in self.FINAL:
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.02)


class DkpOsSandbox:
    """Порт песочницы CE поверх Sandbox Manager DKP OS (уровень «изолированная среда», без понижения).

    Рабочая копия вклада копируется в каталог сеанса (оригинал не меняется); команды выполняются по очереди;
    сеть выключена; окружение — с нуля; пределы времени и памяти — из запроса. Нет уровня — честное
    ``unavailable`` с причиной и предложением ручного экспорта патча."""

    LEVEL = "isolated"

    def __init__(self, sandbox_port):
        self._port = sandbox_port

    def backend_name(self) -> str:
        if self._port is None:
            return "dkp-os:none"
        names = self._port.levels().get(self.LEVEL) or []
        return "dkp-os:" + (names[0] if names else "none")

    def available(self) -> bool:
        return self._port is not None and bool(self._port.levels().get(self.LEVEL))

    def unavailable_reason(self) -> str:
        if self._port is None:
            return "песочница DKP OS модулю не выдана (право sandbox.run:isolated не одобрено)"
        if self.available():
            return ""
        return ("на этом компьютере нет изолированной среды DKP OS; исполнение недоверенного кода отключено, "
                "доступен ручной экспорт патча")

    @property
    def backend(self):
        return self

    def run(self, request: SandboxRunRequest, on_cancel: Optional[Callable[[], bool]] = None,
            deadline_seconds: Optional[float] = None) -> SandboxRunResult:
        from dkp_ce.adapters.sandbox import validate_command
        if not request.network_denied:
            raise Error(DomainErrorCode.INVALID_SCHEMA, "сеть для недоверенного кода вклада не разрешается")
        for command in request.commands:
            validate_command(command)            # без метасимволов оболочки, только тестовые исполнители
        if not self.available():
            return SandboxRunResult(status="unavailable", backend=self.backend_name(),
                                    report={"reason": self.unavailable_reason()})
        from dkpreadeditor.core import sandbox as S
        started = time.monotonic()
        wall = float(deadline_seconds or request.budget_wall_seconds)
        limits = S.Limits(wall_seconds=wall, memory_mb=int(request.budget_memory_mb), processes=64,
                          network=False)                       # сеть недоверенного кода — всегда нет
        env = tuple((k, os.environ[k]) for k in request.env_allowlist
                    if k in os.environ and not S.FORBIDDEN_ENV.search(k))
        profile = S.Profile("ce-contribution", self.LEVEL, limits, runtime=S.python_runtime(),
                            inputs=((request.worktree.path, "."),), env=env)
        token = _Token(on_cancel)
        outs, errs, last = [], [], None
        for command in request.commands:
            argv = shlex.split(command, posix=True)
            if argv and argv[0] in ("python", "python3"):
                argv[0] = S.python_executable()
            last = self._port.run(profile, argv, title=f"вклад CE: {command[:80]}", token=token)
            outs.append(last.stdout)
            errs.append(last.stderr)
            if not last.ok:
                break
        duration = round(time.monotonic() - started, 3)
        status = {"finished": "completed", "failed": "failed", "timeout": "timeout", "cancelled": "cancelled",
                  "refused": "unavailable", "output_limit": "failed"}.get(last.status if last else "", "failed")
        report = {"level": last.level if last else "", "dkp_os_backend": last.backend if last else "",
                  "session": last.session if last else "", "guarantees": list(last.guarantees) if last else [],
                  "reason": last.reason if last else "нет команд"}
        return SandboxRunResult(status=status, exit_code=last.exit_code if last else None,
                                stdout_tail="".join(outs)[-4000:], stderr_tail="".join(errs)[-4000:],
                                duration_seconds=duration, backend=self.backend_name(), report=report)


_STANDALONE: dict = {}
_SHARED_BACKENDS: list = []


def _shared_backends() -> list:
    """Бэкенды Sandbox Manager — общие на процесс: возможности компьютера проверяются пробным запуском один
    раз, а не для каждого профиля CE (каталоги сеансов у профилей свои)."""
    if not _SHARED_BACKENDS:
        from dkpreadeditor.core.sandbox import default_backends
        _SHARED_BACKENDS.extend(default_backends())
    return _SHARED_BACKENDS


def standalone_sandbox_port(profile_dir: Optional[str] = None):
    """Песочница DKP OS для отдельного запуска CE (``python -m dkp_ce``): свой Sandbox Manager в профиле CE,
    порт с уровнем не ниже «изолированная среда», ввод — только из профиля CE. Тот же механизм, что и во
    встроенном режиме; собственных бэкендов у CE больше нет."""
    from dkp_ce.application.context import default_profile_dir
    from dkpreadeditor.core.processes import REGISTRY
    from dkpreadeditor.core.sandbox import ISOLATED, SandboxManager, ScopedSandbox
    profile = os.path.abspath(profile_dir or default_profile_dir())
    port = _STANDALONE.get(profile)
    if port is None:
        manager = SandboxManager(os.path.join(profile, "sandbox"), registry=REGISTRY, backends=_shared_backends())
        port = ScopedSandbox(manager, "plugin:dkp-ce", min_level=ISOLATED, allowed_roots=(profile,))
        _STANDALONE[profile] = port
    return port


# ---------------------------------------------------------------------- активация
class PluginHandle:
    def __init__(self, ctx, services, unsubscribe):
        self.ctx, self.services, self._unsubscribe = ctx, services, unsubscribe

    def deactivate(self) -> None:
        for fn in self._unsubscribe:
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        try:
            from dkp_ce.application.context import shutdown_context
            shutdown_context(self.ctx)
        except Exception:  # noqa: BLE001
            pass
        _ACTIVE.clear()


def _bridge_events(ctx, host_events) -> list:
    if host_events is None:
        return []

    def forward(event):
        try:
            name = event.name if event.name.startswith("ce.") else f"ce.{event.name}"
            host_events.publish(name, dict(getattr(event, "data", {}) or {}))
        except Exception:  # noqa: BLE001 — сбой моста не ломает CE
            pass
    unsubscribe = ctx.events.subscribe("*", forward)
    return [unsubscribe] if callable(unsubscribe) else []


def status(services) -> dict:
    ctx = services.ctx
    out = {"sandbox": ctx.sandbox.backend_name() if ctx.sandbox.available() else ctx.sandbox.unavailable_reason(),
           "network_enabled": bool(getattr(ctx, "network_enabled", False))}
    try:
        out["tasks"] = len(ctx.storage.tasks.list_tasks())
    except Exception as exc:  # noqa: BLE001
        out["tasks"] = f"недоступно: {type(exc).__name__}"
    return out


# Z-EVT-01, CE-P02: чтение задач и состояния вкладов — командами общего реестра DKP OS (палитра, сценарии,
# агенты с правом read). Только сведения каталога и статусы: ни кода вклада, ни автора, ни путей.
def _task_summary(task) -> dict:
    return {"task_id": task.task_id, "title": task.title, "module": task.module, "state": task.state.value,
            "risk_class": task.risk_class.value, "contribution_type": task.contribution_type.value,
            "language": task.language, "estimated_minutes": task.estimated_minutes}


def task_list(services, params: dict) -> dict:
    filters = {k: params[k] for k in ("state", "module", "language", "query") if params.get(k)}
    tasks = services.catalog.list_tasks(filters)
    limit = params.get("limit", 50)
    return {"tasks": [_task_summary(t) for t in tasks[:limit]], "total": len(tasks)}


def task_get(services, params: dict) -> dict:
    task = services.catalog.get_task(params["task_id"])
    out = _task_summary(task)
    out.update(objective=task.objective, base_commit=task.base_commit, license=task.license,
               acceptance=[{"criterion_id": c.criterion_id, "description": c.description,
                            "mandatory": c.mandatory, "verification_method": c.verification_method}
                           for c in task.acceptance])
    return out


def contribution_status(services, params: dict) -> dict:
    contrib = services.workspace.get_contribution(params["contribution_id"])
    cp = services.workspace.cp(contrib.contribution_id)
    return {"contribution_id": contrib.contribution_id, "task_id": contrib.task_id, "state": contrib.state,
            "cp": {"passed": cp.passed, "total": cp.total},
            "criteria": [{"criterion_id": c.criterion_id, "mandatory": c.mandatory, "passing": c.passing,
                          "status": c.status} for c in cp.breakdown],
            "reviews": len(contrib.review_refs)}


_TEXT = {"type": "string", "maxLength": 200}
_ID = {"type": "string", "minLength": 1, "maxLength": 64}


def _register_commands(commands, svc) -> None:
    from dkpreadeditor.core.commands import Command
    from dkpreadeditor.core.schema import object_schema
    commands.register(Command("community.status", "Состояние DKP-CE", lambda c, p: status(svc),
                              params=object_schema({}), permissions=frozenset({"read"}),
                              category="DKP-CE",
                              description="Песочница, сеть, число задач DKP-CE (без содержимого)"))
    commands.register(Command(
        "community.task_list", "Задачи DKP-CE", lambda c, p: task_list(svc, p),
        params=object_schema({"state": {"type": "string", "enum": ["published", "draft", "any"]},
                              "module": _TEXT, "language": {"type": "string", "enum": ["ru", "en", "he"]},
                              "query": _TEXT,
                              "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 50}}),
        result=object_schema({"tasks": {"type": "array"}, "total": {"type": "integer"}}, required=("tasks", "total")),
        permissions=frozenset({"read"}), category="DKP-CE",
        description="Задачи каталога DKP-CE (по умолчанию опубликованные): название, модуль, риск, состояние"))
    commands.register(Command(
        "community.task_get", "Задача DKP-CE", lambda c, p: task_get(svc, p),
        params=object_schema({"task_id": _ID}, required=("task_id",)),
        result=object_schema({"task_id": {"type": "string"}, "acceptance": {"type": "array"}},
                             required=("task_id", "acceptance"), additional=True),
        permissions=frozenset({"read"}), category="DKP-CE",
        description="Задача DKP-CE: цель, базовая версия, критерии приёмки"))
    commands.register(Command(
        "community.contribution_status", "Состояние вклада DKP-CE", lambda c, p: contribution_status(svc, p),
        params=object_schema({"contribution_id": _ID}, required=("contribution_id",)),
        result=object_schema({"state": {"type": "string"}, "cp": {"type": "object"}, "criteria": {"type": "array"}},
                             required=("state", "cp", "criteria"), additional=True),
        permissions=frozenset({"read"}), category="DKP-CE",
        description="Состояние вклада и критериев приёмки (CP); без кода вклада и сведений об авторе"))


def activate(services) -> PluginHandle:
    """Точка входа модуля (dkp-plugin.json → entry)."""
    services.require("commands", "1.0")
    services.require("storage", "1.0")
    from dkp_ce.application import Services
    from dkp_ce.application.context import build_context
    ctx = build_context(profile_dir=services.storage.data_dir())
    ctx.policy = HostPolicyGate(ctx.policy, getattr(services, "permissions", None), getattr(services, "audit", None))
    ctx.sandbox = DkpOsSandbox(getattr(services, "sandbox", None))
    # S-25 §9: фоновые операции CE (проверка вклада в песочнице) — задачи общего планировщика DKP OS
    tasks = getattr(services, "tasks", None)
    if tasks is not None:
        ctx.background = HostTaskExecutor(tasks)
    # рабочие копии вкладов — в каталоге данных CE: только его песочница DKP OS принимает как вход сеанса
    ctx.git.worktree_root = os.path.join(services.storage.data_dir(), "worktrees")
    # DKP OS (CE-F06, CE-P08): токен Hub — в хранилище секретов DKP OS, если пользователь одобрил
    # secret.read/secret.write; прежний токен из профиля переносится. Хранилище недоступно — токен остаётся
    # в профиле до следующего запуска (не теряется)
    ctx.secrets = getattr(services, "identity", None)
    if ctx.secrets is not None:
        try:
            ctx.migrate_hub_token()
        except Exception:  # noqa: BLE001 — недоступность хранилища не мешает запуску CE
            ctx.secrets = None
    signing = getattr(services, "signing", None)
    if signing is not None:
        # D-083: пакет навыка из принятого вклада подписывается ключом CE в Secret Store DKP OS;
        # право signing.sign проверяет DKP OS при каждом вызове
        ctx.package_signer = lambda data: signing.sign_bytes(data, "dkp-ace.skill", "DKP-CE")
    # S-25 §8.4: в DKP OS ИИ — только через DKP OS (задачи DKP-ACE в общем планировщике); HTTP-поставщик
    # из настроек профиля CE здесь не используется, ручной режим остаётся
    from dkp_ce.adapters.ace import ACEProviderRouter, DkpOsACEProvider, ManualACEProvider
    ctx.ace = ACEProviderRouter(manual_provider=ManualACEProvider(),
                                host_provider=DkpOsACEProvider(services.commands))
    svc = Services(ctx)
    unsubscribe = _bridge_events(ctx, getattr(services, "events", None))
    _register_commands(services.commands, svc)
    _ACTIVE["services"] = svc
    return PluginHandle(ctx, svc, unsubscribe)


def create_embedded_widget(services, parent: Optional[Any] = None):
    """Окно CE панелью DKP OS: службы активированного модуля, язык хоста, тема хоста."""
    from dkp_ce.ports import HostContext
    from dkp_ce.ui.main_window import CEWindow
    svc = _ACTIVE.get("services")
    if svc is None:
        raise Error(DomainErrorCode.INVALID_STATE, "модуль DKP-CE не активирован")
    ui = getattr(services, "ui", None)
    host = HostContext(parent=parent, locale=ui.locale() if ui is not None else "ru", theme="")
    return CEWindow(svc, host=host)
