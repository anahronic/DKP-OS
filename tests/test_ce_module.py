# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-CE как встроенный модуль DKP OS (2P, S-25 §7.1, §7.3): активация через менеджер модулей и настоящий
HostServices; права — только от Permission Manager хоста; аудит — в журнал хоста; песочница — Sandbox Manager
DKP OS (собственных бэкендов у CE нет); события — в шину хоста; токен Hub — в хранилище секретов DKP OS
(CE-F06, CE-P08); отключение снимает всё."""
import threading
import time
from pathlib import Path

import pytest

from dkpreadeditor.core import sandbox as S
from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.commands import USER, CommandRegistry
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.grants import PermissionManager
from dkpreadeditor.core.host import build_host_services
from dkpreadeditor.core.modules import ModuleManager
from dkpreadeditor.core.processes import ProcessRegistry
from dkpreadeditor.core.storage import StorageService
from dkpreadeditor.core.tasks import TaskScheduler, TaskSpec

MODULES = Path(__file__).resolve().parents[1] / "modules"
BASE = ["command.read", "task.read", "task.update", "settings.read", "settings.write"]
TASK = {"module": "dkp-os.audio", "base_commit": "0" * 40, "objective": "Удаление тишины из аудио",
        "title": "Удаление тишины", "risk_class": "low",
        "acceptance": [{"criterion_id": "m1", "description": "ручная проверка", "evidence_requirement": "отчёт",
                        "verification_method": "manual_check"}]}


@pytest.fixture
def host(tmp_path):
    bus = EventBus()
    reg = CommandRegistry(bus)
    audit = AuditService(tmp_path / "audit", fsync=False)
    pm = PermissionManager(audit=audit)
    storage = StorageService(tmp_path / "data")
    sandbox = S.SandboxManager(tmp_path / "sbx", audit=audit, registry=ProcessRegistry())
    from dkpreadeditor.core.secrets import MemoryBackend, SecretStore
    secrets = SecretStore(tmp_path / "secrets", MemoryBackend(), audit=audit)

    sched = TaskScheduler(workers=1, reserve=0, bus=bus)      # один исполнитель: очередь проверяется

    def factory(man, granted, info):
        return build_host_services(man, registry=reg, bus=bus, storage=storage, permissions=pm, audit=audit,
                                   tasks=sched, granted=granted, sandbox=sandbox, secrets=secrets)
    mm = ModuleManager(tmp_path / "mm", bundled_root=MODULES, services_factory=factory, audit=audit)
    mm.test_secrets, mm.test_storage, mm.test_sched = secrets, storage, sched
    yield mm, reg, bus, audit, pm
    mm.deactivate_all()
    sched.shutdown()


def ce_services(mm):
    return mm._handles["dkp-ce"][1].services


def test_ce_is_a_valid_bundled_module(host):
    mm, *_ = host
    info = {d["id"]: d for d in mm.discover()}["dkp-ce"]
    assert info["trust"] == "bundled" and info["problems"] == [] and info["compatible"]
    assert "sandbox.run:isolated" in info["permissions"] and "hub.review_decide" in info["permissions"]


def test_ce_activates_and_uses_dkp_os_services(host):
    mm, reg, bus, audit, pm = host
    seen = []
    bus.subscribe("ce.*", lambda e: seen.append(e))
    mm.discover()
    mm.enable("dkp-ce", BASE + ["task.create", "sandbox.run:isolated"])
    assert mm.activate("dkp-ce")["state"] == "active"
    st = reg.execute("community.status", {}, caller=USER)
    assert st["sandbox"] and "tasks" in st
    svc = ce_services(mm)
    from dkp_ce.adapters.host_dkp_os import DkpOsSandbox, HostPolicyGate
    assert isinstance(svc.ctx.policy, HostPolicyGate)
    assert isinstance(svc.ctx.sandbox, DkpOsSandbox)          # не собственные бэкенды CE
    task = svc.catalog.create_task(dict(TASK))
    assert task.title == "Удаление тишины"
    records = [r for r in audit.query() if r.operation == "task.create"]
    assert records and records[-1].actor == "plugin:dkp-ce" and records[-1].decision == "allow"
    assert any(e.name.startswith("ce.") and e.source == "dkp-ce" for e in seen)


def test_ce_cannot_act_without_host_grant(host):
    mm, reg, bus, audit, pm = host
    mm.discover()
    mm.enable("dkp-ce", BASE)                                    # task.create не одобрено
    mm.activate("dkp-ce")
    svc = ce_services(mm)
    from dkp_ce.domain.errors import Error
    with pytest.raises(Error) as err:
        svc.catalog.create_task(dict(TASK))
    assert "хост" in str(err.value)
    assert [r.decision for r in audit.query() if r.operation == "task.create"][-1] == "deny"


def test_ce_sandbox_without_grant_is_honestly_unavailable(host):
    mm, *_ = host
    mm.discover()
    mm.enable("dkp-ce", BASE)                                    # sandbox.run:isolated не одобрено
    mm.activate("dkp-ce")
    sbx = ce_services(mm).ctx.sandbox
    assert not sbx.available() and "sandbox.run:isolated" in sbx.unavailable_reason()


def test_ce_tasks_and_contribution_status_are_dkp_os_commands(host):
    """CE-P02 (Z-EVT-01): задачи и состояние вкладов — команды общего реестра со схемами и правом read;
    вызывающий без read получает отказ; ни кода вклада, ни автора в ответе."""
    import json
    from dkpreadeditor.core.commands import Caller, CommandError
    mm, reg, bus, audit, pm = host
    manifest = json.loads((MODULES / "dkp-ce" / "dkp-plugin.json").read_text(encoding="utf-8"))
    mm.discover()
    mm.enable("dkp-ce", [p for p in manifest["permissions"] if not p.startswith(("hub.", "github."))])
    mm.activate("dkp-ce")
    svc = ce_services(mm)
    for cid in ("community.status", "community.task_list", "community.task_get", "community.contribution_status"):
        cmd = reg.get(cid)
        assert cmd is not None and cmd.permissions == frozenset({"read"}) and cmd.category == "DKP-CE"
    task = svc.catalog.create_task(dict(TASK))
    assert reg.execute("community.task_list", {}, caller=USER) == {"tasks": [], "total": 0}   # черновик
    svc.catalog.publish_task(task.task_id)
    listed = reg.execute("community.task_list", {"query": "тишины"}, caller=USER)
    assert listed["total"] == 1 and listed["tasks"][0]["task_id"] == task.task_id
    assert listed["tasks"][0]["state"] == "published" and listed["tasks"][0]["risk_class"] == "low"
    assert reg.execute("community.task_list", {"module": "other"}, caller=USER)["total"] == 0
    got = reg.execute("community.task_get", {"task_id": task.task_id}, caller=USER)
    assert got["objective"] == TASK["objective"] and [c["criterion_id"] for c in got["acceptance"]] == ["m1"]

    from dkp_ce.application.ideas import IdeaDraft
    idea = IdeaDraft(title=task.title, problem=task.objective, expected_behavior="тишина удалена")
    spec = dict(svc.ideas.propose_spec(idea), base_commit=task.base_commit, approved_by_human=True,
                task_id=task.task_id)
    contrib = svc.ideas.create_contribution_from_idea(idea, spec, author_alias="volunteer")
    st = reg.execute("community.contribution_status", {"contribution_id": contrib.contribution_id}, caller=USER)
    assert st["task_id"] == task.task_id and st["cp"] == {"passed": 0, "total": 1}
    assert st["criteria"] == [{"criterion_id": "m1", "mandatory": True, "passing": False, "status": "no_evidence"}]
    text = json.dumps(st, ensure_ascii=False)
    assert "volunteer" not in text and contrib.author_local_id not in text and "artifact" not in text

    reader = Caller("agent", "reader", permissions={"read"})
    assert reg.execute("community.task_get", {"task_id": task.task_id}, caller=reader)["task_id"] == task.task_id
    with pytest.raises(CommandError) as err:
        reg.execute("community.task_list", {}, caller=Caller("agent", "nobody", permissions=set()))
    assert err.value.code == "permission_denied"
    with pytest.raises(CommandError) as err:
        reg.execute("community.task_get", {"task_id": "missing-task"}, caller=USER)
    assert err.value.code == "failed" and "не найдена" in str(err.value)
    with pytest.raises(CommandError) as err:
        reg.execute("community.task_list", {"limit": 0}, caller=USER)
    assert err.value.code == "invalid_params"
    mm.deactivate("dkp-ce")
    assert all(reg.get(c) is None for c in ("community.task_list", "community.task_get",
                                            "community.contribution_status"))


def test_ce_deactivation_removes_commands_and_grants(host):
    mm, reg, bus, audit, pm = host
    mm.discover()
    mm.enable("dkp-ce", BASE)
    mm.activate("dkp-ce")
    assert pm.grants("plugin:dkp-ce")
    mm.disable("dkp-ce")
    assert reg.get("community.status") is None and pm.grants("plugin:dkp-ce") == []


def test_ce_window_opens_as_a_panel(main_window, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDockWidget
    mm = ModuleManager(tmp_path / "mm", bundled_root=MODULES, services_factory=main_window._module_services,
                       audit=main_window.core.audit)
    monkeypatch.setattr(main_window, "modules", mm)
    mm.discover()
    mm.enable("dkp-ce", BASE)
    mm.activate("dkp-ce")
    dock = main_window.open_module_ui("dkp-ce")
    assert isinstance(dock, QDockWidget) and dock.objectName() == "dkp-ce.main"
    mm.disable("dkp-ce")


def test_ce_hub_token_moves_to_dkp_os_secret_store(host):
    """Токен Hub из профиля CE (SQLite) переносится в хранилище секретов DKP OS при одобренных secret.read и
    secret.write и больше в профиль не пишется; Hub — только по HTTPS (CE-F06, CE-P08)."""
    from dkp_ce.application.context import build_context, shutdown_context
    from dkp_ce.domain.errors import Error
    mm, *_ = host
    pre = build_context(profile_dir=mm.test_storage.data_dir("ce"))          # прежний профиль с токеном
    pre.storage.settings.set("hub_token", "legacy-token")
    shutdown_context(pre)
    mm.discover()
    mm.enable("dkp-ce", BASE + ["secret.read", "secret.write"])
    mm.activate("dkp-ce")
    svc = ce_services(mm)
    assert mm.test_secrets.get("ce.hub_token") == "legacy-token"
    assert svc.ctx.storage.settings.get("hub_token") is None and svc.ctx.hub_token() == "legacy-token"
    with pytest.raises(Error):
        svc.settings.set_network_enabled(True, "http://hub.example.org")      # не loopback — только HTTPS
    assert not svc.ctx.network_enabled
    svc.settings.set_network_enabled(True, "https://hub.example.org", hub_token="new-token")
    assert mm.test_secrets.get("ce.hub_token") == "new-token" and svc.ctx.storage.settings.get("hub_token") is None
    assert "new-token" not in str(svc.ctx.storage.settings.all())


def test_ce_background_work_runs_in_dkp_os_scheduler(host, qtbot):
    """S-25 §9: фоновые операции CE (проверка вклада в песочнице) — задачи общего планировщика DKP OS: видны
    от имени plugin:dkp-ce, отменяются и с экрана CE, и из DKP OS (панель задач), в том числе до запуска."""
    mm, reg, bus, audit, pm = host
    sched = mm.test_sched
    mm.discover()
    mm.enable("dkp-ce", BASE)
    assert mm.activate("dkp-ce")["state"] == "active"
    svc = ce_services(mm)
    from dkp_ce.adapters.host_dkp_os import HostTaskExecutor
    from dkp_ce.ui.widgets.async_runner import AsyncRunner
    assert isinstance(svc.ctx.background, HostTaskExecutor)
    runner = AsyncRunner(executor=svc.ctx.background)
    results, cancelled = [], []
    runner.run("tests", lambda token: "ok", results.append)
    qtbot.waitUntil(lambda: results == ["ok"], timeout=10000)
    [done] = [t for t in sched.list() if t.kind == "ce.tests"]
    assert done.owner == "plugin:dkp-ce" and done.state == "done" and not done.ai

    # отмена из DKP OS: работа видит токен задачи планировщика
    started = threading.Event()

    def long(token):
        started.set()
        while not token.cancelled:
            time.sleep(0.01)
        return "не должно дойти до экрана"
    runner.run("tests", long, results.append, on_cancel=lambda: cancelled.append("host"))
    assert started.wait(10)
    [running] = [t for t in sched.active() if t.owner == "plugin:dkp-ce"]
    assert sched.cancel(running.task_id)
    qtbot.waitUntil(lambda: cancelled == ["host"], timeout=10000)
    assert runner.running_count == 0 and results == ["ok"]

    # отмена с экрана CE, пока задача ждёт в очереди (единственный исполнитель занят)
    gate = threading.Event()
    busy = sched.submit(TaskSpec(
        "test.busy", "user", "занят"), lambda tctx: gate.wait(10))
    runner.run("tests", lambda token: "не должно выполниться", results.append,
               on_cancel=lambda: cancelled.append("queued"))
    assert runner.cancel("tests")
    gate.set()
    sched.wait(busy, timeout=10)
    sched.drain()                                   # доставка итогов (в DKP OS — поток интерфейса)
    qtbot.waitUntil(lambda: cancelled == ["host", "queued"], timeout=10000)
    assert results == ["ok"] and [t for t in sched.active() if t.owner == "plugin:dkp-ce"] == []
