# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-ACE как встроенный модуль DKP OS (2O, S-25 §6.1): активация через менеджер модулей и настоящий
HostServices; права — только от Permission Manager хоста (ACE-C04), аудит — в журнал хоста (ACE-C03),
события — в шину хоста (ACE-C05), команды — тип хоста (ACE-C06), отключение снимает всё."""
import sys
import time
from pathlib import Path

import pytest

from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.commands import USER, CommandRegistry
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.grants import PermissionManager
from dkpreadeditor.core.host import build_host_services
from dkpreadeditor.core.modules import ModuleManager
from dkpreadeditor.core.processes import ProcessRegistry
from dkpreadeditor.core.storage import StorageService
from dkpreadeditor.core.tasks import TaskScheduler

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
    sched = TaskScheduler(workers=2, reserve=0, bus=bus, processes=ProcessRegistry())

    def factory(man, granted, info):
        return build_host_services(man, registry=reg, bus=bus, storage=storage, permissions=pm, audit=audit,
                                   tasks=sched, granted=granted)
    mm = ModuleManager(tmp_path / "mm", bundled_root=MODULES, services_factory=factory, audit=audit)
    mm.test_sched = sched
    yield mm, reg, bus, audit, pm
    mm.deactivate_all()
    sched.shutdown()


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


@pytest.fixture
def sandboxed_host(tmp_path, monkeypatch):
    """Как ``host``, но с Sandbox Manager DKP OS (порт ``sandbox`` при праве ``sandbox.run:isolated``)."""
    import os
    from dkpreadeditor.core import sandbox as S
    from dkpreadeditor.core.processes import ProcessRegistry
    monkeypatch.setenv("DKP_ACE_PROFILE_DIR", str(tmp_path / "ace-standalone"))
    bus = EventBus()
    reg = CommandRegistry(bus)
    audit = AuditService(tmp_path / "audit", fsync=False)
    pm = PermissionManager(audit=audit)
    storage = StorageService(tmp_path / "data")
    sandbox = S.SandboxManager(tmp_path / "sb", audit=audit, registry=ProcessRegistry(), backends=S.default_backends())
    if not sandbox.levels()[S.ISOLATED]:
        if S.ISOLATED in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
            pytest.fail("уровень isolated обязателен в этом окружении, но недоступен")
        pytest.skip("PLATFORM: уровень isolated недоступен")

    def factory(man, granted, info):
        return build_host_services(man, registry=reg, bus=bus, storage=storage, permissions=pm, audit=audit,
                                   granted=granted, sandbox=sandbox)
    mm = ModuleManager(tmp_path / "mm", bundled_root=MODULES, services_factory=factory, audit=audit)
    yield mm, sandbox
    mm.deactivate_all()
    sandbox.stop_all("teardown")


LAB_PERMS = ["command.read", "lab.run", "lab.report", "sandbox.run:isolated"]


@pytest.mark.timeout(600)
def test_ace_lab_stand_runs_in_dkp_os_isolated_sandbox(sandboxed_host, tmp_path):
    """ACE-P02 / S-26: стенд лаборатории — в песочнице DKP OS уровня isolated; недоверенный кандидат из импорта
    исполняется только там (файл хоста ему недоступен), проверяется до запуска без исполнения; без права
    ``sandbox.run:isolated`` импорт отклоняется."""
    mm, sandbox = sandboxed_host
    mm.discover()
    mm.enable("dkp-ace", LAB_PERMS[:3])                                  # песочница не одобрена
    mm.activate("dkp-ace")
    from dkp_ace.domain.errors import Error, ErrorCode
    services = getattr(mm._handles["dkp-ace"][1], "_services", mm._handles["dkp-ace"][1])
    good = tmp_path / "good.py"
    good.write_text((MODULES / "dkp-ace" / "lab_candidates" / "linked_cache.py").read_text(encoding="utf-8"),
                    encoding="utf-8")
    with pytest.raises(Error) as err:
        services.lab.import_candidate(str(good))
    assert err.value.code == ErrorCode.LAB_SANDBOX_REQUIRED
    mm.deactivate("dkp-ace")
    mm.enable("dkp-ace", LAB_PERMS)
    mm.activate("dkp-ace")
    services = getattr(mm._handles["dkp-ace"][1], "_services", mm._handles["dkp-ace"][1])
    run = services.lab.run_comparison()
    decisions = {r["candidate_id"]: r["decision"] for r in run["reports"]}
    assert decisions == {"linked_cache": "eligible_for_human_review", "stale_scan_cache": "rejected"}
    assert all(r["metrics"]["stand"].get("correct_ratio") is not None for r in run["reports"])
    result = services.lab.import_candidate(str(good))
    assert result["decision"] == "eligible_for_human_review" and result["isolation"].startswith("dkp-os:isolated/")
    victim = tmp_path / "victim.txt"
    victim.write_text("original", encoding="utf-8")
    cache = ["class Cache:",
             "    def __init__(self, capacity=512):",
             "        self.d = {}",
             "    def put(self, k, v):",
             "        self.d[k] = v",
             "    def get(self, k):",
             "        return self.d.get(k)", ""]
    # кандидат читает и переписывает файл хоста: файла хоста в песочнице нет (Linux: свой /tmp) или доступ
    # закрыт (Windows: AppContainer) — кандидат падает и отклоняется
    evil = tmp_path / "evil.py"
    evil.write_text("\n".join(["PATH = " + repr(str(victim)),
                               "with open(PATH, encoding='utf-8') as fh:",
                               "    assert fh.read() == 'original'",
                               "with open(PATH, 'w', encoding='utf-8') as fh:",
                               "    fh.write('owned')"] + cache), encoding="utf-8")
    assert services.lab.import_candidate(str(evil))["decision"] == "rejected"
    assert victim.read_text(encoding="utf-8") == "original"           # файл хоста кандидату недоступен
    # только запись: она запрещена (Windows) или попадает во временный каталог самой песочницы (Linux) —
    # решение зависит от платформы, файл хоста не меняется нигде
    writer = tmp_path / "writer.py"
    writer.write_text("\n".join(["PATH = " + repr(str(victim)),
                                 "try:",
                                 "    with open(PATH, 'w', encoding='utf-8') as fh:",
                                 "        fh.write('owned')",
                                 "except OSError:",
                                 "    pass"] + cache), encoding="utf-8")
    services.lab.import_candidate(str(writer))
    assert victim.read_text(encoding="utf-8") == "original"
    nocache = tmp_path / "nocache.py"
    nocache.write_text("\n".join(["import os", "os.remove('x')", ""]), encoding="utf-8")
    with pytest.raises(Error) as err:
        services.lab.import_candidate(str(nocache))                      # проверка до запуска, без исполнения
    assert err.value.code == ErrorCode.INVALID_SCHEMA
    stages = Path(services.ctx.profile_dir) / "lab"
    assert not stages.exists() or list(stages.iterdir()) == []         # каталоги этапа удалены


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


# заглушка llama-server: отвечает на /health (настоящий движок и модель в тестах не нужны)
STUB_SERVER = "\n".join([
    "import sys",
    "from http.server import BaseHTTPRequestHandler, HTTPServer",
    "port = int(sys.argv[sys.argv.index('--port') + 1])",
    "class H(BaseHTTPRequestHandler):",
    "    def do_GET(self):",
    "        self.send_response(200)",
    "        self.end_headers()",
    "        self.wfile.write(b'{}')",
    "    def log_message(self, *a):",
    "        pass",
    "HTTPServer(('127.0.0.1', port), H).serve_forever()", ""])


def test_ace_engine_process_is_started_and_stopped_by_dkp_os(host, tmp_path):
    """ACE-P01: служебный процесс движка (llama-server) запускает DKP OS через порт tasks: учёт от имени ACE с
    признаком ИИ (его видит «Остановить всю ИИ-активность»); остановка движка снимает учёт, отключение модуля
    завершает работающий процесс."""
    from dkpreadeditor.core import platform as P
    mm, *_ = host
    sched = mm.test_sched
    mm.discover()
    mm.enable("dkp-ace", ["command.read", "command.exec", "settings.read"])
    assert mm.activate("dkp-ace")["state"] == "active"
    services = getattr(mm._handles["dkp-ace"][1], "_services", mm._handles["dkp-ace"][1])
    from dkp_ace.adapters.llamacpp import LlamaCppServer
    stub = tmp_path / "stub_server.py"
    stub.write_text(STUB_SERVER, encoding="utf-8")
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")

    class Stub(LlamaCppServer):
        def build_argv(self):
            return [sys.executable, str(stub), "--port", str(self.port)]
    port = services.models._process_port()
    assert port is not None                                  # порт tasks хоста версии 1.1
    server = Stub(sys.executable, str(model), process_port=port)
    assert server.start()["status"] == "started"
    [entry] = [e for e in sched.processes.list() if e.owner == "plugin:dkp-ace"]
    assert entry.ai and entry.title == "DKP-ACE: llama-server" and entry.pid == server._proc.pid
    assert server.stop()["status"] == "stopped"
    assert [e for e in sched.processes.list() if e.owner == "plugin:dkp-ace"] == []

    again = Stub(sys.executable, str(model), process_port=port)
    again.start()
    pid = again._proc.pid
    mm.deactivate("dkp-ace")                                 # модуль отключён — процесс движка завершён
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and P.process_start_time(pid) is not None:
        time.sleep(0.05)
    assert P.process_start_time(pid) is None
    assert [e for e in sched.processes.list() if e.owner == "plugin:dkp-ace"] == []


def test_local_code_agent_is_frozen_in_dkp_os(host):
    """S-28 §3.3, D-092, AI-11: в DKP OS LLM-анализ кода лабораторией ACE заморожен — без вызова модели и без
    скачиваний; принятые службы ACE (ace.generate, ace.task, память) работают."""
    mm, reg, bus, audit, pm = host
    mm.discover()
    mm.enable("dkp-ace", ["command.read", "command.exec", "memory.read", "memory.write", "settings.read", "lab.run"])
    assert mm.activate("dkp-ace")["state"] == "active"
    services = mm._handles["dkp-ace"][1]
    services = getattr(services, "_services", services)
    from dkp_ace.domain.errors import Error, ErrorCode      # модуль подключается при включении
    with pytest.raises(Error) as e:
        services.lab.run_llm_analysis("stale_scan", trials=1)
    assert e.value.code == ErrorCode.POLICY_DENIED and "S-28" in str(e.value)
    assert reg.get("ace.generate") is not None and reg.get("ace.task") is not None
    assert services.memory.observe(services.ctx.user_space, "работает").content == "работает"
