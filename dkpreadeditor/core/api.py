# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Версии контрактов ядра (контракт 17, A1; DKP_CORE_CONTRACTS.md).

Каждая служба ядра — контракт с версией ``MAJOR.MINOR``:
* MINOR — только обратно совместимые добавления (новые необязательные поля, параметры и методы);
* MAJOR — всё остальное; предыдущая MAJOR поддерживается не меньше одного выпуска DKP OS.

Модуль службы объявляет ``CONTRACT_VERSION``; ``CONTRACTS`` здесь обязан с ним совпадать (CT-API-001).
Публичные сигнатуры каждого контракта (``PUBLIC_API``) сравниваются с сохранённым снимком
``tests/contracts/api_snapshot.json``: изменение сигнатуры без изменения версии ловит тест (CT-API-003),
а ``python tools/api_snapshot.py --write`` отказывается обновлять снимок без новой версии.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import importlib
import inspect
import re
from dataclasses import dataclass, field
from typing import Any

# контракт -> (модуль ядра, версия)
CONTRACT_MODULES: dict[str, str] = {
    "commands": "dkpreadeditor.core.commands",
    "events": "dkpreadeditor.core.events",
    "storage": "dkpreadeditor.core.storage",
    "audit": "dkpreadeditor.core.audit",
    "permissions": "dkpreadeditor.core.grants",
    "tasks": "dkpreadeditor.core.tasks",
    "workspaces": "dkpreadeditor.core.workspaces",
    "git": "dkpreadeditor.core.git",
    "plugins": "dkpreadeditor.core.plugins",
    "host": "dkpreadeditor.core.host",
    "identity": "dkpreadeditor.core.secrets",
    "sandbox": "dkpreadeditor.core.sandbox",
    "ui": "dkpreadeditor.shell.modules_ui",
    "signing": "dkpreadeditor.core.signing",
}

CONTRACTS: dict[str, str] = {
    "commands": "1.2",      # 1.1: correlation_id, submit() и Work; 1.2: guard перед стартом фоновой части
    "events": "1.1",        # 1.1: конверт id / correlation_id / schema, области публикации
    "storage": "1.1",      # 1.1: восстановление данных из резервной копии (stage/apply_pending_restore, D-086)
    "audit": "1.0",
    "permissions": "1.0",
    "tasks": "1.1",         # 1.1: служебные процессы модуля через порт tasks (start_process; ACE-P01)
    "workspaces": "1.0",
    "git": "1.2",           # 1.1: worktree без хуков; 1.2: command_config, init_repository, fsmonitor выключен
    "plugins": "1.0",
    "host": "1.5",          # 1.1: порт identity (секреты), параметр secrets; 1.2: порт sandbox; 1.3: порт ui;
                            # 1.4: порт signing (D-083); 1.5: build_host_services(code_root=) — среда исполнения
                            # порта песочницы модуля только из среды Python и кода модуля (C-024)
    "identity": "1.2",      # только секреты (2I); 1.1: подробный итог delete/revoke (QA-002-002); 1.2: состояние unknown (QA-002-002-R1)
    "sandbox": "1.1",      # 2N: Sandbox Manager (S-25 §5); 1.1: длительные сеансы start_service, Profile.writable
    "ui": "1.1",           # контракт 15: панели модуля, язык хоста; 1.1 — вкладки документов, меню, обработчики форматов
    "signing": "1.0",      # подпись пакетов и доверенные издатели (S-25 §10 C, D-083)
    "api": "1.0",
}

# публичные имена контракта: "модуль:объект[.метод]"; сигнатуры входят в снимок
PUBLIC_API: dict[str, tuple[str, ...]] = {
    "commands": ("commands:CommandRegistry.register", "commands:CommandRegistry.unregister",
                 "commands:CommandRegistry.get", "commands:CommandRegistry.execute",
                 "commands:CommandRegistry.submit", "commands:CommandRegistry.describe",
                 "commands:Command", "commands:Caller", "commands:CancelToken.cancel", "commands:Work"),
    "events": ("events:Event", "events:EventBus.publish", "events:EventBus.subscribe",
               "events:EventBus.scoped", "events:ScopedEventBus.publish", "events:ScopedEventBus.subscribe",
               "events:current_correlation", "events:correlation"),
    "storage": ("storage:StorageService.data_dir", "storage:StorageService.scoped",
                "storage:StorageService.settings", "storage:StorageService.backup_paths",
                "storage:StorageService.export_backup", "storage:StorageService.stage_restore",
                "storage:StorageService.pending_restore", "storage:StorageService.cancel_pending_restore",
                "storage:StorageService.apply_pending_restore", "storage:ScopedStorage.data_dir",
                "storage:ScopedStorage.path", "storage:ScopedStorage.write_atomic",
                "storage:ScopedStorage.settings", "storage:ScopedStorage.register_export",
                "storage:ScopedStorage.register_eraser"),
    "audit": ("audit:AuditRecord", "audit:AuditService.append", "audit:AuditService.record",
              "audit:AuditService.query", "audit:AuditService.verify_chain", "audit:AuditService.verify"),
    "permissions": ("grants:Grant", "grants:Decision", "grants:PermissionManager.grant",
                    "grants:PermissionManager.revoke", "grants:PermissionManager.check",
                    "grants:PermissionManager.authorize", "grants:PermissionManager.grants"),
    "tasks": ("tasks:Budget", "tasks:Priority", "tasks:TaskSpec", "tasks:TaskScheduler.submit",
              "tasks:TaskScheduler.cancel", "tasks:TaskScheduler.status", "tasks:TaskScheduler.list",
              "tasks:TaskContext.run_process", "tasks:TaskContext.progress", "host:ScopedTasks.start_process",
              "host:ScopedTasks.processes", "processes:ManagedProcess.alive_tree",
              "processes:ManagedProcess.kill_tree", "processes:ManagedProcess.close"),
    "workspaces": ("workspaces:Workspace", "workspaces:WorkspaceManager.project",
                   "workspaces:WorkspaceManager.create_worktree", "workspaces:WorkspaceManager.create_scratch",
                   "workspaces:WorkspaceManager.resolve", "workspaces:WorkspaceManager.snapshot",
                   "workspaces:WorkspaceManager.changes", "workspaces:WorkspaceManager.restore",
                   "workspaces:WorkspaceManager.dispose"),
    "git": ("git:GitRepo.status", "git:GitRepo.diff", "git:GitRepo.commit", "git:GitRepo.worktree_add",
            "git:GitRepo.worktree_remove", "git:find_root", "git:command_config", "git:init_repository"),
    "plugins": ("plugins:load_manifest", "plugins:check_manifest", "plugins:compatible"),
    "host": ("host:HostServices", "host:HostServices.require", "host:build_host_services"),
    "identity": ("secrets:SecretStore.set", "secrets:SecretStore.get", "secrets:SecretStore.delete",
                 "secrets:SecretStore.revoke", "secrets:SecretStore.rotate", "secrets:SecretStore.list",
                 "secrets:SecretStore.retry_cleanup", "secrets:SecretStore.reconcile",
                 "secrets:SecretStore.scoped", "secrets:ScopedSecrets.get", "secrets:ScopedSecrets.set"),
    "sandbox": ("sandbox:Limits", "sandbox:Profile", "sandbox:Capability", "sandbox:SandboxResult",
                "sandbox:SandboxManager.capabilities", "sandbox:SandboxManager.levels", "sandbox:SandboxManager.plan",
                "sandbox:SandboxManager.run", "sandbox:SandboxManager.active", "sandbox:SandboxManager.history",
                "sandbox:SandboxManager.stop", "sandbox:SandboxManager.stop_all", "sandbox:SandboxManager.recover",
                "sandbox:ScopedSandbox.levels", "sandbox:ScopedSandbox.plan", "sandbox:ScopedSandbox.run",
                "sandbox:SandboxManager.start_service", "sandbox_service:ServiceSession.call",
                "sandbox_service:ServiceSession.notify", "sandbox_service:ServiceSession.stop",
                "sandbox_service:ServiceSession.wait", "sandbox_service:ServiceSession.describe",
                "sandbox_service:ServiceSession.stderr_tail"),
    "ui": ("dkpreadeditor.shell.modules_ui:ScopedUi.add_dock", "dkpreadeditor.shell.modules_ui:ScopedUi.locale",
           "dkpreadeditor.shell.modules_ui:ScopedUi.add_tab", "dkpreadeditor.shell.modules_ui:ScopedUi.register_handler",
           "dkpreadeditor.shell.modules_ui:ScopedUi.add_menu", "dkpreadeditor.shell.modules_ui:ScopedUi.dialog_parent",
           "dkpreadeditor.shell.modules_ui:ScopedUi.status", "dkpreadeditor.shell.modules_ui:ScopedUi.current_tab",
           "dkpreadeditor.shell.modules_ui:ScopedUi.current_host_tab_path"),
    "signing": ("signing:SignatureCheck", "signing:verify_bytes", "signing:sign_bytes", "signing:read_signature",
                "signing:TrustStore.list", "signing:TrustStore.get", "signing:TrustStore.allows",
                "signing:TrustStore.add", "signing:TrustStore.remove", "signing:ScopedSigning.verify_package",
                "signing:ScopedSigning.trusted", "signing:ScopedSigning.signing_key",
                "signing:ScopedSigning.sign_bytes"),
    "api": ("api:ApiInfo.supports", "api:ContractError"),
}

ERROR_CODES = frozenset({"permission_denied", "not_found", "conflict", "unavailable", "cancelled",
                         "invalid_params", "unsupported_contract", "budget_exceeded", "failed"})


class ContractError(Exception):
    """Ошибка службы ядра: машинный код, сообщение для человека (без секретов), подробности."""

    def __init__(self, code: str, message: str = "", details: Any = None):
        if code not in ERROR_CODES:
            raise ValueError(f"неизвестный код ошибки контракта: {code}")
        super().__init__(f"[{code}] {message}" if message else f"[{code}]")
        self.code, self.message, self.details = code, message, details


_VERSION = re.compile(r"^(\d+)(?:\.(\d+))?$")
_CLAUSE = re.compile(r"^(>=|<=|==|!=|>|<)?\s*(\d+(?:\.\d+)?)$")


def parse_version(v: str) -> tuple[int, int]:
    m = _VERSION.match(str(v).strip())
    if not m:
        raise ValueError(f"недопустимая версия контракта: {v!r}")
    return int(m.group(1)), int(m.group(2) or 0)


def version_matches(version: str, spec: str) -> bool:
    """``spec`` — условия через запятую: ``">=1.0,<2"``, ``"==1.1"``, ``"1.0"`` (то же, что ``>=1.0``)."""
    have = parse_version(version)
    clauses = [c.strip() for c in str(spec).split(",") if c.strip()]
    if not clauses:
        raise ValueError("пустое условие версии")
    for clause in clauses:
        m = _CLAUSE.match(clause)
        if not m:
            raise ValueError(f"недопустимое условие версии: {clause!r}")
        op, want = m.group(1) or ">=", parse_version(m.group(2))
        ok = {">=": have >= want, ">": have > want, "<=": have <= want, "<": have < want,
              "==": have == want, "!=": have != want}[op]
        if not ok:
            return False
    return True


@dataclass(frozen=True)
class ApiInfo:
    contracts: dict = field(default_factory=lambda: dict(CONTRACTS))

    def version(self, contract: str) -> str | None:
        return self.contracts.get(contract)

    def supports(self, contract: str, spec: str) -> bool:
        v = self.contracts.get(contract)
        return v is not None and version_matches(v, spec)


def _resolve(ref: str):
    mod_name, _, attr = ref.partition(":")
    full = mod_name if mod_name.startswith("dkpreadeditor.") else f"dkpreadeditor.core.{mod_name}"
    obj = importlib.import_module(full)
    for part in attr.split("."):
        obj = getattr(obj, part)
    return obj


def _stable(value) -> str:
    """Представление значения по умолчанию, не зависящее от порядка хеширования (frozenset и т.п.)."""
    if isinstance(value, (set, frozenset)):
        return "{" + ", ".join(sorted(_stable(v) for v in value)) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_stable(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_stable(k)}: {_stable(v)}" for k, v in sorted(value.items(), key=str)) + "}"
    fields = getattr(type(value), "__dataclass_fields__", None)
    if fields:
        return type(value).__name__ + "(" + ", ".join(f"{n}={_stable(getattr(value, n))}" for n in fields) + ")"
    return repr(value)


def _render(sig: inspect.Signature) -> str:
    parts, star = [], False
    for p in sig.parameters.values():
        if p.kind is p.KEYWORD_ONLY and not star:
            parts.append("*")
            star = True
        prefix = {p.VAR_POSITIONAL: "*", p.VAR_KEYWORD: "**"}.get(p.kind, "")
        if p.kind is p.VAR_POSITIONAL:
            star = True
        text = prefix + p.name
        if p.annotation is not p.empty:
            text += f": {p.annotation}"
        if p.default is not p.empty:
            text += f" = {_stable(p.default)}"
        parts.append(text)
    ret = "" if sig.return_annotation is sig.empty else f" -> {sig.return_annotation}"
    return "(" + ", ".join(parts) + ")" + ret


def signature_of(ref: str) -> str:
    obj = _resolve(ref)
    if inspect.isclass(obj):
        fields = getattr(obj, "__dataclass_fields__", None)
        if fields:   # данные контракта: имена и типы полей
            return "(" + ", ".join(f"{n}: {f.type}" for n, f in fields.items()) + ")"
        try:
            return _render(inspect.signature(obj))
        except (TypeError, ValueError):
            return "()"
    return _render(inspect.signature(obj))


def signature_snapshot() -> dict:
    """{контракт: {"version": ..., "signatures": {имя: сигнатура}}} — для теста-снимка (CT-API-003)."""
    return {name: {"version": CONTRACTS[name], "signatures": {ref: signature_of(ref) for ref in refs}}
            for name, refs in sorted(PUBLIC_API.items())}


def module_versions() -> dict:
    """{контракт: CONTRACT_VERSION модуля} — для сверки с таблицей (CT-API-001)."""
    out = {}
    for name, mod in CONTRACT_MODULES.items():
        out[name] = getattr(importlib.import_module(mod), "CONTRACT_VERSION", None)
    out["api"] = CONTRACT_VERSION
    return out


CONTRACT_VERSION = "1.0"
API = ApiInfo()
