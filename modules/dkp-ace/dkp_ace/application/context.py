# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контекст приложения DKP-ACE: явная DI всех зависимостей (ACE-R02).

Два режима:
* standalone: build_context() — локальный профиль ~/.dkp-ace (или
  DKP_ACE_PROFILE_DIR), StandaloneHostServices с теми же портами;
* embedded: build_services(embedded=...) — службы хоста, отсутствующая
  служба => функция отключается.

Единая точка остановки: stop_all — задания, фоновый монитор, LLM-бэкенд
(дочерние процессы), шина. Никаких сирот (ACE-R13).
"""
from __future__ import annotations

import os
import threading
from typing import Optional

from dkp_ace.adapters.hardware import HardwareMonitor
from dkp_ace.adapters.ngram import NGramEngine, NGramModel
from dkp_ace.domain import EventBus
from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.policy import PolicyGate
from dkp_ace.storage import Storage

APP_NAME = "DKP-ACE"
APP_VERSION = "0.1.0"
DEFAULT_PROFILE_SUBDIR = ".dkp-ace"

# одиночная шина для моста embedded (создаётся здесь, а не глобально в events)
_GLOBAL_BUS: Optional[EventBus] = None
_GLOBAL_BUS_LOCK = threading.Lock()


def global_event_bus() -> EventBus:
    global _GLOBAL_BUS
    with _GLOBAL_BUS_LOCK:
        if _GLOBAL_BUS is None:
            _GLOBAL_BUS = EventBus()
        return _GLOBAL_BUS


def default_profile_dir() -> str:
    override = os.environ.get("DKP_ACE_PROFILE_DIR")
    if override:
        return override
    return os.path.join(os.path.expanduser("~"), DEFAULT_PROFILE_SUBDIR)


class AppContext:
    """Все порты и движки приложения в одном объекте (явная сборка)."""

    def __init__(self, profile_dir: str, storage: Storage, bus: EventBus,
                 gate: PolicyGate, host, hw: HardwareMonitor):
        self.profile_dir = profile_dir
        self.storage = storage
        self.bus = bus
        self.gate = gate
        self.host = host              # HostServices (standalone или embedded)
        self.hw = hw
        self.local_subject: str = ""
        # DKP OS: проверка подписи пакетов навыков (D-083) — None в автономном режиме
        self.signature_checker = None
        # движки создаются сервисами ниже (ленивая инициализация)

    # -- субъект ------------------------------------------------------------------

    @property
    def subject(self) -> str:
        if not self.local_subject:
            identity = self.host.identity
            self.local_subject = identity.local_subject() if identity \
                else self.storage.setting_get("local_subject") or "local-user"
            if self.local_subject == "local-user" and not identity:
                self.storage.setting_set("local_subject", self.local_subject)
        return self.local_subject

    # -- права ------------------------------------------------------------------

    def actor(self) -> str:
        """Актор PolicyGate: локальный пользователь."""
        return "user"

    def authorize(self, operation: str, resource: str = "*") -> None:
        self.gate.authorize(self.actor(), operation, resource)

    # -- пространства памяти ------------------------------------------------------

    @property
    def user_space(self) -> str:
        return f"user:{self.subject}"

    def project_space(self, project_id: str) -> str:
        return f"project:{project_id}"


def build_context(profile_dir: Optional[str] = None) -> AppContext:
    """Собрать контекст standalone (те же порты, локальные реализации)."""
    from dkp_ace.adapters.host_standalone import (StorageAuditSink,
                                                  build_standalone_services)
    profile = os.path.abspath(profile_dir or default_profile_dir())
    os.makedirs(profile, exist_ok=True)
    storage = Storage(os.path.join(profile, "ace", "ace.sqlite"))
    bus = global_event_bus()
    gate = PolicyGate.from_default(StorageAuditSink(storage))
    host = build_standalone_services(storage, profile, gate=gate)
    hw = HardwareMonitor()
    return AppContext(profile, storage, bus, gate, host, hw)


def build_services(embedded=None) -> "Services":  # noqa: F821
    """Собрать фасад сервисов (standalone или embedded)."""
    if embedded is None:
        ctx = build_context()
    else:
        ctx = _build_embedded_context(embedded)
    return Services(ctx)


def _build_embedded_context(adapter) -> AppContext:
    """Контекст встроенного режима: службы хоста как есть."""
    host = adapter.host
    from dkp_ace.adapters.hardware import HardwareMonitor
    # хранилище ACE работает в СВОЁМ каталоге через StorageService хоста
    import os
    import sqlite3
    from dkp_ace.storage import Storage
    data_dir = host.storage.data_dir("ace")
    # host storage может быть файловым; ACE использует свой файл БД
    storage = Storage(os.path.join(data_dir, "ace.sqlite"))
    from dkp_ace.policy.gateway import HostPolicyGate
    gate = HostPolicyGate.for_host(host_audit_sink(host), getattr(host, "permissions", None))   # ACE-C04
    bus = global_event_bus()
    return AppContext(data_dir, storage, bus, gate, host,
                      HardwareMonitor())


def host_audit_sink(host):
    """Аудит-приёмник поверх AuditService хоста (контракт 12)."""
    from dkp_ace.domain import to_iso, utc_now
    from dkp_ace.ports.host_services import AuditRecord
    from dkp_ace.policy import PolicyAuditSink
    audit = host.audit

    class HostAuditSink(PolicyAuditSink):
        def write(self, actor, operation, resource, decision,
                  policy_version="", correlation_id="") -> None:
            # DKP OS (ACE-C03): audit.record хоста; актора ставит хост (подмена невозможна)
            if audit is None:
                raise RuntimeError("служба аудита хоста не выдана")
            audit.record(operation, resource, decision, policy_version=policy_version,
                         correlation_id=correlation_id, ace_actor=actor)

    return HostAuditSink()


def uuid4_hex() -> str:
    import uuid
    return uuid.uuid4().hex


class Services:
    """Фасад всех сервисов приложения (единые use cases для GUI и CLI)."""

    def __init__(self, ctx: AppContext):
        from .chat_service import ChatService
        from .memory_service import MemoryService
        from .memory_engine import MemoryEngine
        from .model_service import ModelService
        from .resource_service import ResourceService
        from .sleep_service import SleepService
        from .skill_service import SkillService
        from .learning_service import LearningService
        from .lab_service import LabService
        from .backup_service import BackupService

        self.ctx = ctx
        self.chat = ChatService(ctx)
        self.memory = MemoryService(ctx)
        self.models = ModelService(ctx)
        self.resources = ResourceService(ctx)
        self.sleep = SleepService(ctx)
        self.skills = SkillService(ctx)
        self.learning = LearningService(ctx)
        self.lab = LabService(ctx)
        self.backup = BackupService(ctx)
        # Memory Engine: гибридный поиск + ранжирование (DEV-002 §3)
        self.memory_engine = MemoryEngine(ctx)
        # задачи в общем планировщике DKP OS (S-25 §9, §10 A/B/E/F)
        from dkp_ace.application.task_service import TaskService
        self.tasks = TaskService(ctx, self.chat)
        # обратные ссылки для взаимных вызовов сервисов (ленивое связывание
        # не нужно: все сервисы создаются одновременно и не циклят шину)
        ctx.memory = self.memory
        ctx.memory_engine = self.memory_engine
        ctx.models = self.models
        ctx.chat = self.chat
        ctx.resources = self.resources
        ctx.sleep = self.sleep
        ctx.skills = self.skills
        ctx.learning = self.learning
        ctx.lab = self.lab
        ctx.backup = self.backup

    def stop_all(self, reason: str = "user") -> dict:
        """Полная остановка ИИ-активности (ACE-R13): задания, монитор,
        переоценка ресурсов, LLM-бэкенды (llama.cpp и Colibri — дочерние
        процессы), сон. Не зависит от движка."""
        results = {}
        try:
            self.resources.stop_reevaluation()
            results["reevaluation"] = "stopped"
        except Exception:  # noqa: BLE001
            results["reevaluation"] = "error"
        try:
            results["backend"] = self.models.stop_backend()
        except Exception as exc:  # noqa: BLE001 — остановка обязательна
            results["backend"] = f"error: {type(exc).__name__}"
        try:
            self.sleep.cancel("stop_all:" + reason)
            results["sleep"] = "cancelled"
        except Exception:  # noqa: BLE001
            results["sleep"] = "error"
        try:
            self.ctx.hw.stop()
            results["monitor"] = "stopped"
        except Exception:  # noqa: BLE001
            results["monitor"] = "error"
        try:
            results["tasks"] = self.tasks.cancel_all()
        except Exception:  # noqa: BLE001
            results["tasks"] = "error"
        try:
            self.chat.cancel_all()
            results["chat"] = "cancelled"
        except Exception:  # noqa: BLE001
            results["chat"] = "error"
        self.ctx.bus.publish("ace.stopped", {"reason": reason})
        return results

    def shutdown(self) -> None:
        self.stop_all("shutdown")
        try:
            self.ctx.storage.close()
        except Exception:  # noqa: BLE001
            pass


def shutdown_context(ctx: AppContext) -> None:
    ctx.hw.stop()
    ctx.storage.close()
