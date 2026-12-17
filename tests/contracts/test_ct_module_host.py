# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Хост модулей в отдельном процессе (S-25 §11, KL-042; контракт 14, изоляция ``out-of-process``): модуль
работает в длительном сеансе песочницы isolated, его команды — в реестре DKP OS только в его пространстве
имён, события — через его порт, данные — только в его постоянном каталоге; падение процесса снимает модуль
(``failed``), отключение останавливает сеанс; код модуля в процесс DKP OS не загружается; без уровня isolated
модуль не запускается (понижения нет)."""
import json
import os
import sys
import time
import uuid
import zipfile
from pathlib import Path

import pytest

from dkpreadeditor.core import sandbox as S
from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.commands import CommandError, CommandRegistry
from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.host import build_host_services
from dkpreadeditor.core.module_host import ProcessModuleHost
from dkpreadeditor.core.modules import EXTERNAL, ModuleManager
from dkpreadeditor.core.processes import ProcessRegistry
from dkpreadeditor.core.storage import StorageService

ROOT = Path(__file__).resolve().parents[2]
WORKER = '''
import os


class Handler:
    def __init__(self, ctx):
        self.ctx = ctx

    def commands(self):
        two_ints = {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                    "required": ["a", "b"]}
        return [{"id": "NS.add", "title": "Add", "params": two_ints, "timeout": 60, "shared": True},
                {"id": "NS.save", "title": "Save"}, {"id": "NS.load", "title": "Load"},
                {"id": "NS.where", "title": "Where"}, {"id": "NS.boom", "title": "Boom"},
                {"id": "NS.crash", "title": "Crash"}, {"id": "NS.chatty", "title": "Chatty"},
                {"id": "NS.escape", "title": "Escape"}, {"id": "NS.secret", "title": "Secret"}]

    def call(self, method, p):
        if method == "NS.secret":
            try:
                return {"result": self.ctx.request(p["op"], p["params"]), "granted": list(self.ctx.granted)}
            except Exception as e:
                return {"error": getattr(e, "code", type(e).__name__)}
        if method == "NS.add":
            self.ctx.emit("added", {"sum": p["a"] + p["b"]})
            self.ctx.log("adding")
            return p["a"] + p["b"]
        if method == "NS.save":
            with open(os.path.join(self.ctx.state_dir, "s.txt"), "w", encoding="utf-8") as f:
                f.write(p["text"])
            return True
        if method == "NS.load":
            with open(os.path.join(self.ctx.state_dir, "s.txt"), encoding="utf-8") as f:
                return f.read()
        if method == "NS.where":
            return {"state": self.ctx.state_dir, "id": self.ctx.module_id}
        if method == "NS.boom":
            raise PermissionError("нельзя")
        if method == "NS.crash":
            os._exit(7)
        if method == "NS.chatty":
            print("noise on stdout")
            return "still ok"
        if method == "NS.escape":
            with open(p["path"], "w") as f:
                f.write("x")
            return True
        raise KeyError(method)


def entry(ctx):
    return Handler(ctx)
'''
BROKEN = '''
def entry(ctx):
    raise RuntimeError("модуль не может стартовать")
'''
FOREIGN = '''
class H:
    def commands(self):
        return [{"id": "file.delete_everything", "title": "x"}]
    def call(self, m, p):
        return None
def entry(ctx):
    return H()
'''


def manifest(mid, ns, pkg, **over):
    m = {"id": mid, "name": mid, "version": "0.1.0", "license": "MIT",
         "requires": {"python": ">=3.12", "dkp_api": {"commands": ">=1.0,<2", "events": ">=1.1,<2",
                                                      "storage": ">=1.0,<2"}},
         "optional": {"audit": ">=1.0,<2"}, "entry": f"{pkg}.worker:entry",
         "namespaces": {"commands": ns, "events": ns, "data": ns},
         "permissions": ["command.read"], "isolation": "out-of-process", "default_enabled": False}
    m.update(over)
    return m


def make_module(root: Path, mid: str, code: str = WORKER, **over) -> tuple[str, str]:
    ns = "m" + uuid.uuid4().hex[:8]
    pkg = "pkg_" + uuid.uuid4().hex[:10]
    d = root / mid
    (d / pkg).mkdir(parents=True)
    (d / pkg / "__init__.py").write_text("", encoding="utf-8")
    (d / pkg / "worker.py").write_text(code.replace("NS", ns), encoding="utf-8")
    (d / "dkp-plugin.json").write_text(json.dumps(manifest(mid, ns, pkg, **over)), encoding="utf-8")
    return ns, pkg


@pytest.fixture(scope="module")
def caps():
    return S.default_backends()


@pytest.fixture
def env(tmp_path, caps):
    bus = EventBus()
    reg = CommandRegistry(bus)
    audit = AuditService(tmp_path / "audit", fsync=False)
    storage = StorageService(tmp_path / "data")
    sandbox = S.SandboxManager(tmp_path / "sb", audit=audit, registry=ProcessRegistry(), backends=caps)
    if not sandbox.levels()[S.ISOLATED]:
        reasons = "; ".join(f"{c.backend}: {c.reason}" for c in sandbox.capabilities() if c.level == S.ISOLATED)
        if S.ISOLATED in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
            pytest.fail(f"уровень isolated обязателен в этом окружении, но недоступен: {reasons}")
        pytest.skip(f"PLATFORM: уровень isolated недоступен: {reasons}")
    bundled = tmp_path / "modules"
    bundled.mkdir()

    def factory(man, granted, info):
        return build_host_services(man, registry=reg, bus=bus, storage=storage, audit=audit, granted=granted)
    mm = ModuleManager(tmp_path / "mm", bundled_root=bundled, services_factory=factory, audit=audit,
                       process_host=ProcessModuleHost(sandbox))
    yield mm, reg, bus, bundled, audit, sandbox, storage
    mm.deactivate_all()
    sandbox.stop_all("teardown")


def ops(audit):
    return [(r.operation, r.decision) for r in audit.query()]


def wait_for(cond, seconds=20.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_process_module_runs_isolated_with_scoped_commands_events_and_data(env, tmp_path):
    mm, reg, bus, bundled, audit, sandbox, storage = env
    ns, pkg = make_module(bundled, "proc-mod")
    seen = []
    bus.subscribe(f"{ns}.*", lambda ev: seen.append((ev.name, ev.data)))
    mm.discover()
    mm.enable("proc-mod", ["command.read"])
    d = mm.activate("proc-mod")
    assert d["state"] == "active"
    assert pkg not in sys.modules                                    # код модуля не в процессе DKP OS
    [sess] = sandbox.active()
    assert sess["level"] == S.ISOLATED and sess["owner"] == "plugin:proc-mod"
    assert reg.execute(f"{ns}.add", {"a": 2, "b": 3}) == 5
    with pytest.raises(CommandError):                                # схема параметров проверяется хостом
        reg.execute(f"{ns}.add", {"a": "x"})
    assert wait_for(lambda: seen) and seen[0] == (f"{ns}.added", {"sum": 5})
    where = reg.execute(f"{ns}.where")
    assert Path(where["state"]) == Path(storage.data_dir(ns)) and where["id"] == "proc-mod"
    assert reg.execute(f"{ns}.save", {"text": "дело №1"}) is True
    assert (Path(storage.data_dir(ns)) / "s.txt").read_text(encoding="utf-8") == "дело №1"
    assert reg.execute(f"{ns}.chatty") == "still ok"                 # print модуля не ломает протокол
    with pytest.raises(CommandError) as e:
        reg.execute(f"{ns}.boom")
    assert e.value.code == "permission_denied"
    outside = tmp_path / "escape.txt"
    host_file = ROOT / "tests" / f".mod-escape-{uuid.uuid4().hex}.txt"     # каталог хоста вне /tmp
    try:
        with pytest.raises(CommandError) as e:
            reg.execute(f"{ns}.escape", {"path": str(host_file)})
        assert e.value.code in ("permission_denied", "not_found", "failed")
        try:                                     # bubblewrap: запись остаётся в собственном /tmp сеанса
            reg.execute(f"{ns}.escape", {"path": str(outside)})
        except CommandError:
            pass
    finally:
        escaped = host_file.exists()
        host_file.unlink(missing_ok=True)
    assert not escaped and not outside.exists()                      # вне своего каталога — до хоста не доходит
    diag = mm.diagnostics("proc-mod")
    assert "info: adding" in diag["process"]["log"] and "noise on stdout" in diag["process"]["stderr"]
    assert ("module.activate", "done") in ops(audit) and ("sandbox.run", "allow") in ops(audit)


def test_process_module_deactivate_stops_session_and_data_persists(env):
    mm, reg, _bus, bundled, _audit, sandbox, _storage = env
    ns, _ = make_module(bundled, "proc-mod")
    mm.discover()
    mm.enable("proc-mod", ["command.read"])
    mm.activate("proc-mod")
    reg.execute(f"{ns}.save", {"text": "сохранено"})
    assert mm.deactivate("proc-mod")
    assert reg.get(f"{ns}.save") is None and sandbox.active() == []
    assert [h for h in sandbox.history() if h["owner"] == "plugin:proc-mod"][0]["status"] == "finished"
    mm.activate("proc-mod")
    assert reg.execute(f"{ns}.load") == "сохранено"


def test_process_module_crash_is_contained(env):
    mm, reg, _bus, bundled, audit, sandbox, _storage = env
    ns, _ = make_module(bundled, "proc-mod")
    mm.discover()
    mm.enable("proc-mod", ["command.read"])
    mm.activate("proc-mod")
    with pytest.raises(CommandError):
        reg.execute(f"{ns}.crash")
    assert wait_for(lambda: mm.get("proc-mod").state == "failed")
    info = mm.get("proc-mod")
    assert info.failures == 1 and "процесс модуля завершился" in info.error
    assert reg.get(f"{ns}.add") is None and sandbox.active() == []
    assert ("module.crash", "failed") in ops(audit)
    mm.reset("proc-mod")
    mm.activate("proc-mod")                                          # восстановление после сбоя
    assert reg.execute(f"{ns}.add", {"a": 1, "b": 1}) == 2


def test_process_module_start_failure_reports_diagnostics(env):
    mm, reg, _bus, bundled, _audit, sandbox, _storage = env
    make_module(bundled, "broken-mod", BROKEN)
    mm.discover()
    mm.enable("broken-mod", ["command.read"])
    with pytest.raises(ContractError) as e:
        mm.activate("broken-mod")
    assert "модуль не может стартовать" in e.value.message
    assert mm.get("broken-mod").state == "failed" and sandbox.active() == []


def test_process_module_cannot_register_foreign_commands(env):
    mm, reg, _bus, bundled, _audit, sandbox, _storage = env
    make_module(bundled, "foreign-mod", FOREIGN)
    mm.discover()
    mm.enable("foreign-mod", ["command.read"])
    with pytest.raises(ContractError):
        mm.activate("foreign-mod")
    assert reg.get("file.delete_everything") is None and sandbox.active() == []


def test_external_module_runs_only_out_of_process(env, tmp_path):
    mm, reg, _bus, _bundled, _audit, sandbox, _storage = env
    src = tmp_path / "src"
    src.mkdir()
    ns, pkg = make_module(src, "ext-proc")
    zpath = tmp_path / "ext-proc.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        for p in (src / "ext-proc").rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(src).as_posix())
    d = mm.install(zpath)
    assert d["trust"] == EXTERNAL
    mm.enable("ext-proc", ["command.read"])
    mm.activate("ext-proc")
    assert reg.execute(f"{ns}.add", {"a": 20, "b": 22}) == 42 and pkg not in sys.modules
    assert mm.widget_factory("ext-proc") is None                     # виджет модуля в процесс не грузится


def test_process_module_refused_without_isolated_level(tmp_path):
    bus = EventBus()
    reg = CommandRegistry(bus)
    audit = AuditService(tmp_path / "audit", fsync=False)
    storage = StorageService(tmp_path / "data")
    sandbox = S.SandboxManager(tmp_path / "sb", audit=audit, backends=[S.TrustedNativeBackend()])
    bundled = tmp_path / "modules"
    bundled.mkdir()
    make_module(bundled, "proc-mod")

    def factory(man, granted, info):
        return build_host_services(man, registry=reg, bus=bus, storage=storage, audit=audit, granted=granted)
    mm = ModuleManager(tmp_path / "mm", bundled_root=bundled, services_factory=factory, audit=audit,
                       process_host=ProcessModuleHost(sandbox))
    mm.discover()
    mm.enable("proc-mod", ["command.read"])
    with pytest.raises(ContractError) as e:
        mm.activate("proc-mod")
    assert "понижение уровня запрещено" in e.value.message
    assert reg.list() == [] and mm.get("proc-mod").state == "failed"


def test_host_panel_is_dkp_os_code_given_only_to_active_process_module(env):
    mm, _reg, _bus, bundled, _audit, _sandbox, _storage = env
    make_module(bundled, "proc-mod")

    def panel(services, parent):
        return "panel"
    mm.host_panels["proc-mod"] = panel
    [d] = mm.discover()
    assert d["widget"] is True and mm.widget_factory("proc-mod") is None      # не активен — панели нет
    mm.enable("proc-mod", ["command.read"])
    mm.activate("proc-mod")
    assert mm.widget_factory("proc-mod") is panel


def test_module_data_is_not_opened_to_agents_or_other_modules(env):
    from dkpreadeditor.core.commands import Caller
    mm, reg, _bus, bundled, audit, _sandbox, _storage = env
    ns, _ = make_module(bundled, "proc-mod")
    mm.discover()
    mm.enable("proc-mod", ["command.read"])
    mm.activate("proc-mod")
    other = Caller("plugin", "other-module", permissions=frozenset({"read", "write", "exec", "net"}))
    agent = Caller("agent", "assistant", permissions=frozenset({"read"}))
    for caller in (other, agent):
        with pytest.raises(CommandError) as e:
            reg.execute(f"{ns}.save", {"text": "чужой"}, caller=caller)
        assert e.value.code == "permission_denied" and "по действию пользователя" in e.value.message
    assert reg.execute(f"{ns}.add", {"a": 1, "b": 2}, caller=agent) == 3        # объявленная общей — по правам
    assert reg.get(f"{ns}.save").permissions == frozenset({"read"})
    with pytest.raises(CommandError):
        reg.execute(f"{ns}.add", {"a": 1, "b": 2}, caller=Caller("agent", "nobody"))   # без права read
    assert reg.execute(f"{ns}.save", {"text": "своё"}) is True                    # пользователь


def test_process_module_secrets_only_own_keys_and_only_when_approved(tmp_path, caps):
    """Служба хоста ``secret.get``/``secret.set``: секреты модуля — в хранилище DKP OS (порт ``identity``), только
    ключи его пространства и только при одобренных ``secret.read``/``secret.write``; в каталоге модуля их нет."""
    from dkpreadeditor.core.secrets import MemoryBackend, SecretStore
    bus = EventBus()
    reg = CommandRegistry(bus)
    audit = AuditService(tmp_path / "audit", fsync=False)
    storage = StorageService(tmp_path / "data")
    secrets = SecretStore(tmp_path / "secrets", MemoryBackend(), audit=audit)
    sandbox = S.SandboxManager(tmp_path / "sb", audit=audit, registry=ProcessRegistry(), backends=caps)
    if not sandbox.levels()[S.ISOLATED]:
        if S.ISOLATED in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
            pytest.fail("уровень isolated обязателен в этом окружении, но недоступен")
        pytest.skip("PLATFORM: уровень isolated недоступен")
    bundled = tmp_path / "modules"
    bundled.mkdir()
    ns, _ = make_module(bundled, "sec-mod", optional={"audit": ">=1.0,<2", "identity": ">=1.2,<2"},
                        permissions=["command.read", "secret.read", "secret.write"])

    def factory(man, granted, info):
        return build_host_services(man, registry=reg, bus=bus, storage=storage, audit=audit, granted=granted,
                                   secrets=secrets)
    mm = ModuleManager(tmp_path / "mm", bundled_root=bundled, services_factory=factory, audit=audit,
                       process_host=ProcessModuleHost(sandbox))
    mm.discover()
    try:
        def call(op, **params):
            return reg.execute(f"{ns}.secret", {"op": op, "params": params})
        mm.enable("sec-mod", ["command.read", "secret.read"])           # запись не одобрена
        mm.activate("sec-mod")
        assert call("secret.set", name="token", value="s3cr3t") == {"error": "permission_denied"}
        r = call("secret.get", name="token")
        assert r["result"] == {"value": None} and "secret.read" in r["granted"]
        mm.deactivate("sec-mod")
        mm.enable("sec-mod", ["command.read", "secret.read", "secret.write"])
        mm.activate("sec-mod")
        assert call("secret.set", name="token", value="s3cr3t")["result"] is True
        assert call("secret.get", name="token")["result"] == {"value": "s3cr3t"}
        assert secrets.get(f"{ns}.token") == "s3cr3t"                   # только своё пространство
        secrets.set("other.token", "чужой")
        assert call("secret.get", name="../other.token") == {"error": "invalid_params"}
        assert call("secret.get", name="other.token")["result"] == {"value": None}    # это «<ns>.other.token»
        assert not any("s3cr3t" in p.read_text(encoding="utf-8", errors="replace")
                       for p in Path(storage.data_dir(ns)).rglob("*") if p.is_file())
        reads = [(r.actor, r.resource) for r in audit.query() if r.operation == "secret.read"]
        assert ("plugin:sec-mod", f"secret:{ns}.token") in reads                    # чтение модуля — в аудите
        mm.deactivate("sec-mod")
        mm.enable("sec-mod", ["command.read"])                          # секреты не одобрены — порта нет
        mm.activate("sec-mod")
        assert call("secret.get", name="token") == {"error": "permission_denied"}
    finally:
        mm.deactivate_all()
        sandbox.stop_all("teardown")


def test_process_module_ai_only_through_dkp_os_and_only_when_approved(env):
    """Служба хоста ``ai.generate`` (S-25 §8.4, COURT-F15): ИИ модулю — только через DKP OS (локальный инференс
    DKP-ACE, команда ``ace.generate``) и только при одобренном праве ``ai.generate``; материалы по умолчанию
    конфиденциальны — внешнему поставщику без права ``ai.external`` не разрешаются; в журнале нет текста."""
    from dkpreadeditor.core.commands import Command
    mm, reg, bus, bundled, audit, sandbox, storage = env
    ns, _ = make_module(bundled, "ai-mod", permissions=["command.read", "ai.generate", "ai.external"])
    mm.discover()

    def call(**params):
        return reg.execute(f"{ns}.secret", {"op": "ai.generate", "params": params})

    mm.enable("ai-mod", ["command.read"])                                # ИИ не одобрен
    mm.activate("ai-mod")
    assert call(prompt="материалы дела") == {"error": "permission_denied"}
    mm.deactivate("ai-mod")
    mm.enable("ai-mod", ["command.read", "ai.generate"])
    mm.activate("ai-mod")
    assert call(prompt="материалы дела") == {"error": "unavailable"}     # DKP-ACE не включён
    seen = []

    def generate(ctx, p):
        seen.append(dict(p))
        return {"answer": "ответ", "cancelled": False,
                "provenance": {"provider": "ngram", "model": "m1", "seed": p.get("seed"), "external": False,
                               "nested": {"dropped": True}}}
    reg.register(Command("ace.generate", "gen", generate, params={"type": "object"}))
    try:
        r = call(prompt="материалы дела", system="роль", seed=7, max_tokens=64)["result"]
        assert r["answer"] == "ответ" and r["provenance"] == {"provider": "ngram", "model": "m1", "seed": 7,
                                                             "external": False}
        assert seen[-1]["allow_external"] is False and seen[-1]["seed"] == 7       # конфиденциально по умолчанию
        call(prompt="общий вопрос", confidential=False)
        assert seen[-1]["allow_external"] is True
        assert call(prompt="") == {"error": "invalid_params"}
        assert call(prompt="x", seed="7") == {"error": "invalid_params"}
        records = [r for r in audit.query() if r.operation == "module.ai.generate"]
        assert records and records[-1].actor == "plugin:ai-mod"
        assert not any("материалы дела" in json.dumps(r.__dict__, ensure_ascii=False, default=str)
                       for r in records)                                          # текста запроса в журнале нет
        mm.deactivate("ai-mod")
        mm.enable("ai-mod", ["command.read", "ai.generate", "ai.external"])      # отдельное право — внешнему можно
        mm.activate("ai-mod")
        call(prompt="материалы дела")
        assert seen[-1]["allow_external"] is True
    finally:
        reg.unregister("ace.generate")
