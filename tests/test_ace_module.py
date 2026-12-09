# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-ACE как встроенный модуль DKP OS (2O, S-25 §6.1): активация через менеджер модулей и настоящий
HostServices; права — только от Permission Manager хоста (ACE-C04), аудит — в журнал хоста (ACE-C03),
события — в шину хоста (ACE-C05), команды — тип хоста (ACE-C06), отключение снимает всё."""
from pathlib import Path

import pytest

from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.commands import USER, CommandRegistry
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.grants import PermissionManager
from dkpreadeditor.core.host import build_host_services
from dkpreadeditor.core.modules import ModuleManager
from dkpreadeditor.core.storage import StorageService

ROOT = Path(__file__).resolve().parents[1]
MODULES = ROOT / "modules"


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setenv("DKP_ACE_PROFILE_DIR", str(tmp_path / "ace-standalone"))   # standalone не используется
    bus = EventBus()
    reg = CommandRegistry(bus)
    audit = AuditService(tmp_path / "audit", fsync=False)
    pm = PermissionManager(audit=audit)
    storage = StorageService(tmp_path / "data")

    def factory(man, granted, info):
        return build_host_services(man, registry=reg, bus=bus, storage=storage, permissions=pm, audit=audit,
                                   granted=granted)
    mm = ModuleManager(tmp_path / "mm", bundled_root=MODULES, services_factory=factory, audit=audit)
    yield mm, reg, bus, audit, pm
    mm.deactivate_all()


def test_ace_is_discovered_as_a_valid_bundled_module(host):
    mm, *_ = host
    info = {d["id"]: d for d in mm.discover()}["dkp-ace"]
    assert info["trust"] == "bundled" and info["problems"] == [] and info["compatible"]
    assert info["license"] == "AGPL-3.0-or-later" and "memory.write" in info["permissions"]


def test_ace_activates_registers_commands_and_bridges_events(host):
    mm, reg, bus, audit, pm = host
    seen = []
    bus.subscribe("ace.*", lambda e: seen.append(e))
    mm.discover()
    mm.enable("dkp-ace", ["command.read", "command.exec", "memory.read", "memory.write", "settings.read"])
    assert mm.activate("dkp-ace")["state"] == "active"
    assert reg.get("ace.status") is not None and reg.get("ace.stop_all") is not None
    status = reg.execute("ace.status", {}, caller=USER)
    assert "engine" in status and "resource_profile" in status
    services = mm._handles["dkp-ace"][1]          # Services ACE (handle модуля хранит их)
    services = getattr(services, "_services", services)
    space = services.ctx.user_space
    rec = services.memory.observe(space, "DKP OS встроил ACE")
    assert rec.content == "DKP OS встроил ACE"
    # аудит — в журнал хоста от имени модуля, а не «user» ACE
    records = [r for r in audit.query() if r.operation == "memory.write"]
    assert records and records[-1].actor == "plugin:dkp-ace" and records[-1].decision == "allow"
    # события ace.* внутренней шины ACE доходят до шины хоста; источник ставит хост (ACE-C05)
    from dkp_ace.application.context import global_event_bus
    global_event_bus().publish("ace.test.bridge", {"n": 1})
    bridged = [e for e in seen if e.name == "ace.test.bridge"]
    assert bridged and bridged[-1].source == "dkp-ace" and bridged[-1].data == {"n": 1}


def test_ace_cannot_grant_itself_permissions(host):
    """ACE-C04: без одобренного права хост отказывает, даже если политика ACE разрешает."""
    mm, reg, bus, audit, pm = host
    mm.discover()
    mm.enable("dkp-ace", ["command.read", "memory.read"])       # memory.write не одобрено
    mm.activate("dkp-ace")
    services = mm._handles["dkp-ace"][1]
    services = getattr(services, "_services", services)
    from dkp_ace.domain.errors import Error
    with pytest.raises(Error) as err:
        services.memory.observe(services.ctx.user_space, "запись без права")
    assert "хост" in str(err.value)
    denied = [r for r in audit.query() if r.operation == "memory.write"]
    assert denied and denied[-1].decision == "deny"


def test_ace_deactivation_removes_commands_and_revokes_grants(host):
    mm, reg, bus, audit, pm = host
    mm.discover()
    mm.enable("dkp-ace", ["command.read", "command.exec", "memory.write"])
    mm.activate("dkp-ace")
    assert pm.grants("plugin:dkp-ace")
    mm.disable("dkp-ace")
    assert reg.get("ace.status") is None
    assert pm.grants("plugin:dkp-ace") == []


def test_ace_generate_serves_other_subsystems_locally_without_keeping_their_text(host):
    """COURT-F15 / S-25 §8.4: ``ace.generate`` — поставщик службы DKP OS ``ai.generate``: только локальный движок
    (``external: False``), воспроизводимо по seed, с происхождением; запрос и ответ не сохраняются в памяти ACE
    и не уходят в события; без одобренного ACE права ``inference.generate`` хост отказывает."""
    mm, reg, bus, audit, pm = host
    seen = []
    bus.subscribe("*", lambda e: seen.append(e))
    mm.discover()
    mm.enable("dkp-ace", ["command.read", "memory.read"])                # inference.generate не одобрено
    mm.activate("dkp-ace")
    services = getattr(mm._handles["dkp-ace"][1], "_services", mm._handles["dkp-ace"][1])
    services.models.ngram.model.train(["истец требует возврата долга по договору займа"] * 3)
    from dkpreadeditor.core.commands import CommandError
    with pytest.raises(CommandError):
        reg.execute("ace.generate", {"prompt": "истец требует"}, caller=USER)
    mm.deactivate("dkp-ace")
    mm.enable("dkp-ace", ["command.read", "memory.read", "inference.generate"])
    mm.activate("dkp-ace")
    services = getattr(mm._handles["dkp-ace"][1], "_services", mm._handles["dkp-ace"][1])
    services.models.ngram.model.train(["истец требует возврата долга по договору займа"] * 3)
    before = len(services.ctx.storage.memory_list())
    request = {"prompt": "секретные материалы: истец требует", "seed": 3, "max_tokens": 8}
    first = reg.execute("ace.generate", request, caller=USER)
    second = reg.execute("ace.generate", request, caller=USER)
    assert first["answer"] and first["answer"] == second["answer"]          # воспроизводимо по seed
    prov = first["provenance"]
    assert prov["external"] is False and prov["provider"] == "ngram" and prov["seed"] == 3
    assert prov["source"] == "dkp-ace" and prov["memory_used"] is False
    assert len(services.ctx.storage.memory_list()) == before               # в памяти ACE ничего не осталось
    assert not any("секретные материалы" in str(e.data) for e in seen)    # и в событиях хоста тоже


def test_ace_window_opens_as_a_panel_in_dkp_os(main_window, tmp_path, monkeypatch, dialogs):
    """Интерфейс ACE — панель главного окна DKP OS: язык хоста, без собственной таблицы стилей, тот же
    экземпляр служб, что и у активированного модуля; отключение убирает панель."""
    from PySide6.QtWidgets import QDockWidget
    monkeypatch.setenv("DKP_ACE_PROFILE_DIR", str(tmp_path / "ace-standalone"))
    mm = ModuleManager(tmp_path / "mm", bundled_root=MODULES, services_factory=main_window._module_services,
                       audit=main_window.core.audit)
    monkeypatch.setattr(main_window, "modules", mm)
    mm.discover()
    mm.enable("dkp-ace", ["command.read", "command.exec", "memory.read", "settings.read"])
    mm.activate("dkp-ace")
    dock = main_window.open_module_ui("dkp-ace")
    assert isinstance(dock, QDockWidget) and dock.objectName() == "dkp-ace.main"
    win = dock.widget()
    assert win.objectName() == "dkp_ace_root" and win.styleSheet() == ""        # тема хоста
    from dkp_ace.adapters.host_embedded import _ACTIVE
    assert win._svc is _ACTIVE["services"]
    mm.disable("dkp-ace")
    assert main_window.findChild(QDockWidget, "dkp-ace.main") is None or not dock.isVisible()
