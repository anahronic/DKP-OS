# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Менеджер модулей (S-25 §11, контракт 14, ADR-0019): CT-PLG-001…005 на настоящих модулях —
обнаружение, проверка, включение с одобрением прав, активация, сбой активации, отключение, внешние модули
(не в процессе ядра), установка из пакета, удаление, восстановление после сбоев, аудит."""
import json
import uuid
import zipfile
from pathlib import Path

import pytest

from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.commands import CommandRegistry
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.host import build_host_services
from dkpreadeditor.core.modules import BUNDLED, EXTERNAL, ModuleManager
from dkpreadeditor.core.storage import StorageService

GOOD = '''
from dkpreadeditor.core.commands import Command

STATE = {"deactivated": False}


class Handle:
    def deactivate(self):
        STATE["deactivated"] = True


def activate(services):
    services.require("commands", "1.0")
    services.commands.register(Command("NS.hello", "Hello", lambda ctx, p: "hi", permissions={"read"}))
    services.events.publish("NS.started", {})
    return Handle()
'''
BAD = '''
def activate(services):
    raise RuntimeError("модуль сломан")
'''


def manifest(mid, ns, pkg, **over):
    m = {"id": mid, "name": mid, "version": "0.1.0", "license": "AGPL-3.0-or-later",
         "requires": {"python": ">=3.12", "dkp_api": {"commands": ">=1.0,<2", "events": ">=1.1,<2",
                                                      "storage": ">=1.0,<2"}},
         "optional": {"audit": ">=1.0,<2"}, "entry": f"{pkg}.host:activate",
         "namespaces": {"commands": ns, "events": ns, "data": ns},
         "permissions": ["command.read", "secret.read"], "isolation": "in-process-ui", "default_enabled": False}
    m.update(over)
    return m


def make_module(root: Path, mid: str, code: str, **over) -> tuple[str, str]:
    ns = "m" + uuid.uuid4().hex[:8]
    pkg = "pkg_" + uuid.uuid4().hex[:10]
    d = root / mid
    (d / pkg).mkdir(parents=True)
    (d / pkg / "__init__.py").write_text("", encoding="utf-8")
    (d / pkg / "host.py").write_text(code.replace("NS", ns), encoding="utf-8")
    (d / "dkp-plugin.json").write_text(json.dumps(manifest(mid, ns, pkg, **over)), encoding="utf-8")
    return ns, pkg


@pytest.fixture
def env(tmp_path):
    bus = EventBus()
    reg = CommandRegistry(bus)
    audit = AuditService(tmp_path / "audit", fsync=False)
    storage = StorageService(tmp_path / "data")
    bundled = tmp_path / "modules"
    bundled.mkdir()

    def factory(man, granted, info):
        return build_host_services(man, registry=reg, bus=bus, storage=storage, audit=audit, granted=granted)
    mm = ModuleManager(tmp_path / "mm", bundled_root=bundled, services_factory=factory, audit=audit)
    return mm, reg, bundled, audit


def ops(audit):
    return [(r.operation, r.decision) for r in audit.query()]


def test_ct_plg_004_enable_requires_user_and_shows_requested_permissions(env):
    mm, reg, bundled, audit = env
    ns, _ = make_module(bundled, "good-mod", GOOD)
    [info] = mm.discover()
    assert info["trust"] == BUNDLED and info["state"] == "verified" and info["permissions"] == ["command.read",
                                                                                              "secret.read"]
    with pytest.raises(ContractError):                       # не включён пользователем — не активируется
        mm.activate("good-mod")
    with pytest.raises(ContractError):                       # права, которых модуль не просил, не выдаются
        mm.enable("good-mod", ["command.read", "fs.write:home"])
    mm.enable("good-mod", ["command.read"])
    d = mm.activate("good-mod")
    assert d["state"] == "active" and d["granted"] == ["command.read"]
    assert reg.get(f"{ns}.hello") is not None
    assert mm.services("good-mod").identity is None            # secret.read не одобрено — порта нет
    assert ("module.enable", "done") in ops(audit) and ("module.activate", "done") in ops(audit)


def test_ct_plg_003_deactivate_removes_everything(env):
    mm, reg, bundled, _ = env
    ns, pkg = make_module(bundled, "good-mod", GOOD)
    mm.discover()
    mm.enable("good-mod", ["command.read"])
    mm.activate("good-mod")
    import importlib
    state = importlib.import_module(f"{pkg}.host").STATE
    assert mm.disable("good-mod")["state"] == "disabled"
    assert reg.get(f"{ns}.hello") is None and state["deactivated"] is True


def test_ct_plg_002_activation_failure_does_not_break_the_host(env):
    mm, reg, bundled, audit = env
    make_module(bundled, "bad-mod", BAD)
    ns, _ = make_module(bundled, "good-mod", GOOD)
    mm.discover()
    mm.enable("bad-mod", [])
    mm.enable("good-mod", ["command.read"])
    out = mm.activate_enabled()
    assert out["good-mod"] == "active" and "сломан" in out["bad-mod"]
    bad = mm.diagnostics("bad-mod")
    assert bad["state"] == "failed" and "RuntimeError" in bad["error"] and bad["failures"] == 1
    assert reg.get(f"{ns}.hello") is not None                  # другой модуль работает
    assert ("module.activate", "failed") in ops(audit)
    assert mm.reset("bad-mod")["failures"] == 0


def test_ct_plg_001_incompatible_or_broken_manifest_is_not_enabled(env):
    mm, _reg, bundled, _ = env
    make_module(bundled, "future-mod", GOOD, requires={"python": ">=3.12", "dkp_api": {"commands": ">=9.0"}})
    make_module(bundled, "broken-mod", GOOD, permissions=["not a permission"])
    infos = {i["id"]: i for i in mm.discover()}
    assert not infos["future-mod"]["compatible"] and infos["future-mod"]["reasons"]
    assert infos["broken-mod"]["problems"]
    for mid in ("future-mod", "broken-mod"):
        with pytest.raises(ContractError):
            mm.enable(mid, [])


def test_ct_plg_005_host_works_without_modules(env):
    mm, reg, _bundled, _ = env
    assert mm.discover() == [] and mm.activate_enabled() == {}
    assert reg.list() == []


def _package(tmp_path, mid, code, **over) -> Path:
    src = tmp_path / ("src-" + uuid.uuid4().hex[:6])
    src.mkdir()
    make_module(src, mid, code, **over)
    zpath = tmp_path / f"{mid}.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        for p in (src / mid).rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(src).as_posix())
    return zpath


def test_external_module_installs_but_never_runs_in_the_core_process(env, tmp_path):
    mm, reg, _bundled, audit = env
    pkg = _package(tmp_path, "ext-mod", GOOD, isolation="out-of-process")
    d = mm.install(pkg)
    assert d["trust"] == EXTERNAL and d["state"] == "verified" and not d["enabled"]
    mm.enable("ext-mod", ["command.read"])
    with pytest.raises(ContractError) as e:
        mm.activate("ext-mod")
    assert "не загружается" in e.value.message and reg.list() == []
    assert mm.remove("ext-mod") and all(i["id"] != "ext-mod" for i in mm.discover())
    assert ("module.install", "done") in ops(audit) and ("module.remove", "done") in ops(audit)


def test_update_replaces_external_module_and_never_grants_new_rights(env, tmp_path):
    """S-25 §11 «обновление»: установка новой версии поверх внешнего модуля заменяет его код; одобренные права
    сохраняются только в пределах прежнего одобрения — новое право новой версии пользователь одобряет сам."""
    mm, _reg, _bundled, audit = env
    mm.install(_package(tmp_path, "ext-upd", GOOD, isolation="out-of-process", permissions=["command.read"]))
    mm.enable("ext-upd", ["command.read"])
    d = mm.install(_package(tmp_path, "ext-upd", GOOD, isolation="out-of-process", version="0.2.0",
                            permissions=["command.read", "secret.read"]))
    assert d["version"] == "0.2.0" and d["enabled"] and d["granted"] == ["command.read"]
    assert set(d["permissions"]) == {"command.read", "secret.read"}
    d = mm.install(_package(tmp_path, "ext-upd", GOOD, isolation="out-of-process", version="0.3.0",
                            permissions=["secret.read"]))
    assert d["version"] == "0.3.0" and d["granted"] == []                # снятое из манифеста право не остаётся
    assert [op for op in ops(audit) if op[0] == "module.install"] == [("module.install", "done")] * 3
    assert len([p for p in (mm.installed).iterdir()]) == 1                # одна копия модуля, без остатков


def test_install_rejects_unsafe_packages_and_bundled_replacement(env, tmp_path):
    mm, _reg, bundled, _ = env
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("../escape.txt", "x")
    with pytest.raises(ContractError):
        mm.install(evil)
    assert not (tmp_path / "escape.txt").exists()
    make_module(bundled, "good-mod", GOOD)
    with pytest.raises(ContractError):                       # встроенный модуль подменить нельзя
        mm.install(_package(tmp_path, "good-mod", GOOD))
    mm.discover()
    with pytest.raises(ContractError):                       # и удалить нельзя — только отключить
        mm.remove("good-mod")


def test_state_survives_restart(env, tmp_path):
    mm, reg, bundled, audit = env
    ns, _ = make_module(bundled, "good-mod", GOOD)
    mm.discover()
    mm.enable("good-mod", ["command.read"])
    mm.activate("good-mod")
    mm.deactivate_all()
    assert reg.get(f"{ns}.hello") is None
    mm2 = ModuleManager(tmp_path / "mm", bundled_root=bundled, services_factory=mm.services_factory, audit=audit)
    assert mm2.activate_enabled() == {"good-mod": "active"}
    assert reg.get(f"{ns}.hello") is not None
    mm2.deactivate_all()
