# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Фасад ``HostServices`` (S-21 §4) и манифест модуля (контракт 14, A9): CT-HST-001…004,
CT-PLG-001, 003, 005; CT-CMD-001, 006."""
import json
import re
import threading
import time
from pathlib import Path

import pytest

from dkpreadeditor.core.api import ApiInfo, ContractError
from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.commands import Command, CommandError, CommandRegistry
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.grants import PermissionManager
from dkpreadeditor.core.host import build_host_services
from dkpreadeditor.core.plugins import REQUIRED, check_manifest, compatible, load_manifest
from dkpreadeditor.core.storage import StorageService
from dkpreadeditor.core.tasks import TaskScheduler, TaskSpec
from dkpreadeditor.core.workspaces import WorkspaceManager

ROOT = Path(__file__).resolve().parents[2]


def manifest(**over):
    m = {"id": "dkp-ce", "name": "DKP Community Engine", "version": "0.2.0", "license": "AGPL-3.0-or-later",
         "requires": {"python": ">=3.12", "dkp_api": {"commands": ">=1.0,<2", "events": ">=1.1,<2",
                                                      "storage": ">=1.0,<2"}},
         "optional": {"audit": ">=1.0,<2", "permissions": ">=1.0,<2", "tasks": ">=1.0,<2"},
         "entry": "dkp_ce.host:activate", "namespaces": {"commands": "community", "events": "ce", "data": "ce"},
         "permissions": ["command.read", "fs.read:workspace"], "isolation": "out-of-process",
         "default_enabled": False}
    m.update(over)
    return m


@pytest.fixture
def host(tmp_path):
    bus = EventBus()
    reg = CommandRegistry(bus)
    audit = AuditService(tmp_path / "audit", fsync=False)
    wsm = WorkspaceManager(tmp_path / "workspaces")
    pm = PermissionManager(audit=audit, workspaces=wsm)
    tasks = TaskScheduler(workers=2, reserve=1, bus=bus)
    st = StorageService(tmp_path / "data")
    yield dict(registry=reg, bus=bus, storage=st, permissions=pm, audit=audit, tasks=tasks, workspaces=wsm)
    tasks.shutdown()


def test_manifest_schema_file_matches_validator():
    schema = json.loads((ROOT / "docs" / "contracts" / "dkp-plugin.schema.json").read_text(encoding="utf-8"))
    assert re.search(r"/dkp-plugin/\d+\.\d+$", schema["$id"])
    assert tuple(schema["required"]) == REQUIRED
    assert check_manifest(manifest()) == []


@pytest.mark.parametrize("over,needle", [
    ({"default_enabled": True}, "default_enabled"), ({"id": "Bad Id"}, "id"),
    ({"namespaces": {"commands": "git"}}, "занято"), ({"namespaces": {"data": "agents"}}, "занято"),
    # DKP-BUG-015: каталоги ядра с грантами модулей и доверенными издателями
    ({"namespaces": {"data": "modules"}}, "занято"), ({"namespaces": {"data": "signing"}}, "занято"),
    ({"namespaces": {"data": "sandbox"}}, "занято"), ({"namespaces": {"data": "deps"}}, "занято"),
    ({"isolation": "kernel"}, "isolation"), ({"entry": "rm -rf"}, "entry"),
    ({"requires": {"dkp_api": {"commands": ">=x"}}}, "dkp_api"),
])
def test_bad_manifests_are_rejected(over, needle, tmp_path):
    problems = check_manifest(manifest(**over))
    assert problems and any(needle in p for p in problems)
    p = tmp_path / "dkp-plugin.json"
    p.write_text(json.dumps(manifest(**over)), encoding="utf-8")
    with pytest.raises(ContractError):
        load_manifest(p)


def test_ct_plg_001_incompatible_api_is_rejected():
    ok, reasons = compatible(manifest(requires={"dkp_api": {"commands": ">=2.0"}}))
    assert not ok and "commands" in reasons[0]
    ok, reasons = compatible(manifest(requires={"dkp_api": {"network": ">=1.0"}}))
    assert not ok and "нет" in reasons[0]
    assert compatible(manifest()) == (True, [])


def test_ct_hst_001_undeclared_service_is_none(host):
    h = build_host_services(manifest(optional={}), **host)
    s = h.services
    assert s.commands is not None and s.events is not None and s.storage is not None
    for name in ("audit", "permissions", "tasks", "workspaces", "git", "sandbox", "network", "identity", "agents",
                 "ui", "capabilities"):
        assert getattr(s, name) is None, name
    with pytest.raises(ContractError) as e:
        s.require("tasks", "1.0")
    assert e.value.code == "unsupported_contract"
    assert s.require("events", "1.1") is s.events
    with pytest.raises(ContractError):
        s.require("events", "1.2")


def test_ct_hst_002_storage_isolated_between_modules(host):
    ce = build_host_services(manifest(), **host).services
    other = build_host_services(manifest(id="other-mod", namespaces={"commands": "other", "events": "other",
                                                                     "data": "other"}), **host).services
    ce.storage.write_atomic("secret.txt", b"ce-only")
    with pytest.raises(ContractError):
        other.storage.data_dir("ce")
    with pytest.raises(ContractError):
        other.storage.read_bytes("../ce/secret.txt")
    assert not Path(other.storage.path("secret.txt")).exists()


def test_ct_hst_003_revocation_applies_before_next_call(host):
    h = build_host_services(manifest(), **host)
    pm = host["permissions"]
    g = pm.grant("plugin:dkp-ce", ["fs.read"], ["net:*"], confirm=False)
    port = h.services.permissions
    assert port.authorize("fs.read", "net:host:example.org").allowed
    pm.revoke(g.grant_id)
    assert not port.authorize("fs.read", "net:host:example.org").allowed


def test_ct_hst_004_ports_unavailable_after_deactivate(host):
    h = build_host_services(manifest(), granted=["command.read"], **host)
    s = h.services
    s.commands.register(Command("community.list", "List", lambda c, p: [1], permissions={"read"}))
    got = []
    s.events.subscribe("document.*", got.append)
    release = threading.Event()

    def w(ctx):
        while not release.is_set():
            ctx.check()
            time.sleep(0.01)
    tid = s.tasks.submit(TaskSpec("ce.job", "ignored", "job"), w)
    host["permissions"].grant("plugin:dkp-ce", ["fs.read"], ["*"], confirm=False)
    h.deactivate()
    assert host["registry"].get("community.list") is None
    host["bus"].publish("document.opened")
    assert got == []
    assert host["tasks"].wait(tid, 5).state == "cancelled"
    assert host["permissions"].grants("plugin:dkp-ce") == []
    for call in (lambda: s.commands.execute("community.list"), lambda: s.events.publish("ce.x"),
                 lambda: s.storage.data_dir(), lambda: s.audit.record("x.y"), lambda: s.tasks.list(),
                 lambda: s.permissions.check("fs.read", "x"), lambda: s.require("commands", "1.0")):
        with pytest.raises(ContractError) as e:
            call()
        assert e.value.code == "unavailable"


def test_ct_cmd_001_commands_only_in_own_namespace(host):
    s = build_host_services(manifest(), granted=["command.read"], **host).services
    s.commands.register(Command("community.list", "List", lambda c, p: [1], permissions={"read"}))
    with pytest.raises(ContractError):
        s.commands.register(Command("git.evil", "Evil", lambda c, p: None))
    assert s.commands.execute("community.list") == [1]


def test_plugin_command_rights_are_limited_to_granted(host):
    reg = host["registry"]
    reg.register(Command("file.delete", "Delete", lambda c, p: "deleted", permissions={"write", "dangerous"}))
    s = build_host_services(manifest(), granted=["command.read"], **host).services
    with pytest.raises(CommandError) as e:
        s.commands.execute("file.delete")
    assert e.value.code == "permission_denied"
    # право, которого нет в манифесте, не выдаётся, даже если «одобрено»
    s2 = build_host_services(manifest(), granted=["command.write"], **host).services
    assert s2.commands.caller.permissions == frozenset()


def test_tasks_port_only_sees_own_tasks(host):
    s = build_host_services(manifest(), **host).services
    other = host["tasks"].submit(TaskSpec("x", "user", "user task"), lambda ctx: 1)
    tid = s.tasks.submit(TaskSpec("ce.job", "spoofed-owner", "job"), lambda ctx: 2)
    host["tasks"].wait(tid, 5)
    assert [t.owner for t in s.tasks.list()] == ["plugin:dkp-ce"]
    assert not s.tasks.cancel(other)
    with pytest.raises(ContractError):
        s.tasks.status(other)


def test_audit_port_writes_as_module_and_reads_own(host):
    s = build_host_services(manifest(), **host).services
    s.audit.record("ce.review", "contribution:1", "done", reviewer="r1")
    host["audit"].record("user", "op.x", "r")
    assert [r.actor for r in s.audit.query()] == ["plugin:dkp-ce"]
    assert not hasattr(s.audit, "append") and not hasattr(s.audit, "verify")


def test_ct_plg_005_dkp_os_does_not_import_subsystems():
    pkg = ROOT / "dkpreadeditor"
    offenders = [str(p.relative_to(ROOT)) for p in pkg.rglob("*.py")
                 if re.search(r"^\s*(import|from)\s+(dkp_ce|dkp_ace)\b", p.read_text(encoding="utf-8"), re.M)]
    assert offenders == []


def test_api_info_is_reported():
    h = build_host_services(manifest(), api=ApiInfo({"commands": "1.1", "events": "1.1", "storage": "1.0"}))
    assert h.services.api.supports("events", ">=1.1") and h.services.commands is None


# ---------------------------------------------------------------------- порт sandbox (2N)
def test_ct_hst_sandbox_port_requires_approved_level(host, tmp_path):
    from dkpreadeditor.core import sandbox as S
    sbx = S.SandboxManager(tmp_path / "sbx", backends=[S.TrustedNativeBackend()])
    m = manifest(optional={"sandbox": ">=1.0,<2"},
                 permissions=["command.read", "sandbox.run:isolated", "sandbox.run:trusted-native"])
    assert build_host_services(m, sandbox=sbx, **host).services.sandbox is None      # право не одобрено
    h = build_host_services(m, sandbox=sbx, granted=["sandbox.run:isolated"], **host)
    port = h.services.sandbox
    assert port is not None and port.min_level == S.ISOLATED
    with pytest.raises(ContractError) as e:                     # ниже одобренного уровня — нельзя
        port.run(S.Profile("p", S.TRUSTED), ["x"])
    assert e.value.code == "permission_denied"
    with pytest.raises(ContractError):                          # каталоги хоста на чтение — не модулю
        port.run(S.Profile("p", S.ISOLATED, read_only=(str(tmp_path),)), ["x"])
    with pytest.raises(ContractError):                          # ввод вне каталогов модуля
        port.run(S.Profile("p", S.ISOLATED, inputs=((str(tmp_path), "in"),)), ["x"])
    res = port.run(S.Profile("p", S.ISOLATED), ["x"])            # isolated здесь нет — честный отказ
    assert res.status == "refused"
    h.deactivate()
    with pytest.raises(ContractError):
        port.run(S.Profile("p", S.ISOLATED), ["x"])


def test_ct_hst_sandbox_port_runs_as_module_and_stops_on_deactivate(host, tmp_path):
    import sys
    import threading
    import time
    from dkpreadeditor.core import sandbox as S
    sbx = S.SandboxManager(tmp_path / "sbx", backends=[S.TrustedNativeBackend()])
    m = manifest(optional={"sandbox": ">=1.0,<2"}, permissions=["sandbox.run:trusted-native"])
    h = build_host_services(m, sandbox=sbx, granted=["sandbox.run:trusted-native"], **host)
    port = h.services.sandbox
    data = Path(h.services.storage.data_dir())
    (data / "in.txt").write_text("module data", encoding="utf-8")
    prof = S.Profile("p", S.TRUSTED, inputs=((str(data / "in.txt"), "in.txt"),), runtime=S.python_runtime())
    res = port.run(prof, [sys.executable, "-I", "-c", "print(open('in.txt').read())"])
    assert res.ok and res.stdout.strip() == "module data"
    assert sbx.history()[0]["owner"] == "plugin:dkp-ce"
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", port.run(
        S.Profile("p", S.TRUSTED, runtime=S.python_runtime()), [sys.executable, "-I", "-c", "import time;time.sleep(60)"])))
    t.start()
    deadline = time.monotonic() + 15
    while not sbx.active() and time.monotonic() < deadline:
        time.sleep(0.05)
    h.deactivate()                                              # сеансы модуля останавливаются
    t.join(15)
    assert out["r"].status == "cancelled"
