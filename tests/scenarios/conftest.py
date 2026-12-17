# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Общая обвязка сквозных сценариев S-25 §10: подсистемы включаются менеджером модулей DKP OS с настоящими
службами хоста — реестр команд, шина событий, Permission Manager, аудит, общий планировщик задач, Sandbox
Manager, Secret Store (память вместо хранилища ОС) и служба signing. Планировщик — отдельный экземпляр на тест
(без потока интерфейса), чтобы задачи разных тестов не смешивались."""
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from scenario_helpers import MODULES


@pytest.fixture
def dkp(tmp_path, monkeypatch):
    from dkpreadeditor.core import module_host
    from dkpreadeditor.core import sandbox as S
    from dkpreadeditor.core.audit import AuditService
    from dkpreadeditor.core.commands import CommandRegistry
    from dkpreadeditor.core.events import EventBus
    from dkpreadeditor.core.grants import PermissionManager
    from dkpreadeditor.core.host import build_host_services
    from dkpreadeditor.core.modules import ModuleManager
    from dkpreadeditor.core.processes import ProcessRegistry
    from dkpreadeditor.core.secrets import MemoryBackend, SecretStore
    from dkpreadeditor.core.signing import TrustStore
    from dkpreadeditor.core.storage import StorageService
    from dkpreadeditor.core.tasks import TaskScheduler

    monkeypatch.setenv("DKP_ACE_PROFILE_DIR", str(tmp_path / "ace-standalone"))     # не используется
    base = Path(tempfile.mkdtemp(prefix="dkps-"))   # короткие пути: модуль Court в песочнице (предел Windows)
    bus = EventBus()
    reg = CommandRegistry(bus)
    audit = AuditService(base / "audit", fsync=False)
    pm = PermissionManager(audit=audit)
    storage = StorageService(base / "data")
    processes = ProcessRegistry()
    sched = TaskScheduler(workers=4, bus=bus, processes=processes)
    reg.scheduler = sched
    sandbox = S.SandboxManager(base / "sbx", audit=audit, registry=processes)
    secrets = SecretStore(base / "secrets", MemoryBackend(), audit=audit)
    trust = TrustStore(base / "signing" / "trusted.json", audit=audit)

    def factory(man, granted, info):
        return build_host_services(man, registry=reg, bus=bus, storage=storage, permissions=pm, audit=audit,
                                   tasks=sched, granted=granted, sandbox=sandbox, secrets=secrets, signing=trust)
    mm = ModuleManager(base / "mm", bundled_root=MODULES, services_factory=factory, audit=audit,
                       process_host=module_host.ProcessModuleHost(sandbox))
    mm.discover()
    ns = SimpleNamespace(mm=mm, reg=reg, bus=bus, audit=audit, pm=pm, sched=sched, sandbox=sandbox,
                         secrets=secrets, trust=trust, processes=processes, tmp=tmp_path)
    try:
        yield ns
    finally:
        mm.deactivate_all()
        sandbox.stop_all("teardown")
        sched.shutdown()
        shutil.rmtree(base, ignore_errors=True)
