# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sandbox Manager (2N, S-25 §5; контракт 6): CT-SBX-001…006, политика уровней без понижения, запрошенные и
обеспеченные пределы, окружение, импорт результатов, остановка, аудит, восстановление.

Тесты уровня ``isolated`` выполняются на каждой платформе, где уровень обнаружен (Windows — AppContainer,
Linux — bubblewrap). В CI переменная ``DKP_REQUIRE_SANDBOX=isolated`` превращает отсутствие уровня в
ошибку, а не в пропуск: гарантия должна быть проверена, а не предположена."""
import json
import os
import socket
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from dkpreadeditor.core import platform as P
from dkpreadeditor.core import sandbox as S
from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.processes import ProcessRegistry

PY = S.python_executable()
RUNTIME = S.python_runtime()


@pytest.fixture(scope="module")
def caps():
    """Обнаружение один раз на модуль (пробный запуск занимает секунды)."""
    return S.default_backends()


@pytest.fixture
def mgr(tmp_path, caps):
    audit = AuditService(tmp_path / "audit", fsync=False)
    m = S.SandboxManager(tmp_path / "sandbox", audit=audit, registry=ProcessRegistry(), backends=caps)
    yield m
    m.stop_all("teardown")


def need_level(m, level):
    if m.levels()[level]:
        return
    reasons = "; ".join(f"{c.backend}: {c.reason}" for c in m.capabilities() if c.level == level)
    if level in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
        pytest.fail(f"уровень {level} обязателен в этом окружении, но недоступен: {reasons}")
    pytest.skip(f"PLATFORM: уровень {level} недоступен: {reasons}")


def need_isolated(m):
    need_level(m, S.ISOLATED)


def iso(**kw):
    return S.Profile("test-isolated", S.ISOLATED, S.Limits(**kw), runtime=RUNTIME)


def native(**kw):
    return S.Profile("test-native", S.TRUSTED, S.Limits(**kw), runtime=RUNTIME)


def py(code, *args):
    return [PY, "-I", "-c", code, *map(str, args)]


def ops(audit):
    return [(r.operation, r.decision) for r in audit.query()]


# ---------------------------------------------------------------------- политика
def test_ct_sbx_006_unavailable_level_is_refused_without_downgrade(tmp_path):
    audit = AuditService(tmp_path / "audit", fsync=False)
    m = S.SandboxManager(tmp_path / "sb", audit=audit, backends=[S.TrustedNativeBackend()])
    res = m.run(S.Profile("p", S.ISOLATED), py("print(1)"), owner="ce")
    assert res.status == "refused" and "понижение уровня запрещено" in res.reason
    assert res.exit_code is None and res.stdout == ""                 # ничего не запускалось
    assert ("sandbox.refuse", "deny") in ops(audit)
    assert not (tmp_path / "sb" / "sessions").exists() or not any((tmp_path / "sb" / "sessions").iterdir())


def test_sbx_missing_required_guarantee_is_refused(mgr):
    plan = mgr.plan(S.Profile("p", S.TRUSTED, required=("fs_isolation",)))
    assert not plan.ok and "fs_isolation" in plan.reason


def test_sbx_stronger_level_only_when_allowed(tmp_path):
    m = S.SandboxManager(tmp_path / "sb", backends=[S.UnavailableBackend("r", S.RESTRICTED, "нет"),
                                                    S.TrustedNativeBackend()])
    assert not m.plan(S.Profile("p", S.RESTRICTED)).ok
    # trusted-native слабее restricted — даже с allow_stronger не выбирается (понижения нет)
    assert not m.plan(S.Profile("p", S.RESTRICTED, allow_stronger=True)).ok
    assert m.plan(S.Profile("p", S.TRUSTED, allow_stronger=True)).backend.name == "native"


def test_sbx_requested_and_enforced_limits_are_distinguished(mgr):
    plan = mgr.plan(native(memory_mb=256, processes=4, cpu_share=0.5))
    assert plan.ok and plan.requested["memory_mb"] == 256
    assert plan.enforced["memory_mb"] is True and plan.enforced["wall_seconds"] is True
    windows = P.os_name() == "windows"
    assert plan.enforced["processes"] is windows and plan.enforced["cpu_share"] is windows
    if not windows:          # обязательный, но не обеспеченный предел — отказ
        assert not mgr.plan(S.Profile("p", S.TRUSTED, S.Limits(processes=4), required=("processes",))).ok


def test_sbx_secret_like_env_cannot_be_passed():
    for name in ("GITHUB_TOKEN", "OPENAI_API_KEY", "SSH_AUTH_SOCK", "AWS_ACCESS_KEY_ID", "MY_PASSWORD", "DBUS_X"):
        with pytest.raises(ContractError):
            S.Profile("p", S.TRUSTED, env=((name, "x"),))
    S.Profile("p", S.TRUSTED, env=(("LEVEL", "1"),))


# ---------------------------------------------------------------------- исполнение (все уровни)
def test_ct_sbx_003_host_env_not_visible_native(mgr, monkeypatch):
    monkeypatch.setenv("DKP_SBX_MARKER_TOKEN", "leak-" + uuid.uuid4().hex)
    res = mgr.run(native(), py("import os,json;print(json.dumps(sorted(os.environ)))"), owner="t")
    assert res.ok, res.stderr
    names = json.loads(res.stdout)
    assert "DKP_SBX_MARKER_TOKEN" not in names and "PATH" in names


def test_ct_sbx_004_timeout_kills_the_whole_tree(mgr):
    code = ("import subprocess,sys,time;"
            "c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
            "print(c.pid,flush=True);time.sleep(60)")
    res = mgr.run(native(wall_seconds=3), py(code), owner="t")
    assert res.status == "timeout"
    child = int(res.stdout.split()[0])
    deadline = time.monotonic() + 5
    while P.process_start_time(child) is not None and time.monotonic() < deadline:
        time.sleep(0.1)
    assert P.process_start_time(child) is None, "потомок пережил тайм-аут"


def test_sbx_output_limit_stops_the_process(mgr):
    res = mgr.run(native(output_bytes=10_000), py("import sys\nwhile True: sys.stdout.write('x'*65536)"), owner="t")
    assert res.status == "output_limit" and res.truncated and len(res.stdout) <= 10_000


def test_sbx_stop_all_cancels_running_session(mgr):
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", mgr.run(native(), py("import time;time.sleep(60)"),
                                                                     owner="agent", ai=True)))
    t.start()
    deadline = time.monotonic() + 15
    while not mgr.active() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert mgr.active() and mgr.active()[0]["status"] == "running"
    assert mgr.stop_all("user", ai_only=True)
    t.join(15)
    assert out["r"].status == "cancelled" and mgr.active() == []


def test_sbx_stop_all_via_process_registry(mgr):
    """agent.stop_all останавливает и задачи песочницы: они в общем реестре процессов с признаком ИИ."""
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", mgr.run(native(), py("import time;time.sleep(60)"),
                                                                     owner="agent", ai=True)))
    t.start()
    deadline = time.monotonic() + 15
    while not mgr.registry.list(ai=True) and time.monotonic() < deadline:
        time.sleep(0.05)
    mgr.registry.stop_where(lambda e: e.ai)
    t.join(15)
    assert out["r"].status == "cancelled"


def test_ct_sbx_005_inputs_are_copies_and_results_imported_safely(mgr, tmp_path):
    src = tmp_path / "project"
    src.mkdir()
    (src / "a.txt").write_text("original", encoding="utf-8")
    dest = tmp_path / "results"
    dest.mkdir()
    (dest / "keep.log").write_text("mine", encoding="utf-8")
    prof = S.Profile("p", S.TRUSTED, inputs=((str(src), "proj"),), runtime=RUNTIME)
    code = ("import os;open('proj/a.txt','w').write('changed');"
            "os.makedirs('out',exist_ok=True);open('out/r.json','w').write('{}');open('keep.log','w').write('x');"
            "open('skip.bin','w').write('x')")
    res = mgr.run(prof, py(code), owner="t", outputs=("out/*.json", "keep.log"), output_dest=dest)
    assert res.ok, res.stderr
    assert (src / "a.txt").read_text(encoding="utf-8") == "original"      # оригинал не изменён
    assert (dest / "out" / "r.json").exists() and not (dest / "skip.bin").exists()
    assert (dest / "keep.log").read_text(encoding="utf-8") == "mine"       # существующее не перезаписано
    assert "out/r.json" in res.imported


def test_sbx_input_outside_workspace_rejected(mgr, tmp_path):
    (tmp_path / "f").write_text("x")
    res = mgr.run(S.Profile("p", S.TRUSTED, inputs=((str(tmp_path / "f"), "../escape"),)), py("print(1)"), owner="t")
    assert res.status == "error" and "вне рабочей области" in res.reason


def test_sbx_audit_session_dir_and_ledger(mgr, tmp_path):
    res = mgr.run(native(), py("print('ok')"), owner="court", title="анализ")
    assert res.ok
    assert ("sandbox.run", "allow") in ops(mgr.audit) and ("sandbox.finish", "done") in ops(mgr.audit)
    assert not (tmp_path / "sandbox" / "sessions" / res.session).exists()   # каталог сеанса удалён
    assert mgr._ledger() == {}
    h = mgr.history()[0]
    assert h["owner"] == "court" and h["status"] == "finished" and h["level"] == S.TRUSTED


def test_sbx_recover_removes_leftovers_of_a_crash(tmp_path):
    m = S.SandboxManager(tmp_path / "sb", backends=[S.TrustedNativeBackend()])
    left = tmp_path / "sb" / "sessions" / "deadbeef0000"
    (left / "work").mkdir(parents=True)
    (left / "work" / "f").write_text("x")
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").write_text("keep")
    try:          # ссылка из каталога сеанса наружу: уборка по ней не идёт
        os.symlink(victim, left / "work" / "link", target_is_directory=True)
    except OSError:
        pass
    m.dir.mkdir(parents=True, exist_ok=True)
    m.ledger_path.write_text(json.dumps({"deadbeef0000": {"dir": str(left), "container": ""}}), encoding="utf-8")
    assert m.recover() == ["deadbeef0000"]
    assert not left.exists() and (victim / "keep").exists()


def test_sbx_audit_failure_blocks_launch(tmp_path):
    class Broken:
        def record(self, *a, **k):
            raise OSError("disk full")
    m = S.SandboxManager(tmp_path / "sb", audit=Broken(), backends=[S.TrustedNativeBackend()])
    res = m.run(native(), py("open('x','w')"), owner="t")
    assert res.status == "error" and "аудит" in res.reason and res.exit_code is None


# ---------------------------------------------------------------------- уровень isolated (CT-SBX-001…005)
def test_ct_sbx_001_network_is_blocked_isolated(mgr):
    need_isolated(mgr)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    try:
        code = ("import socket,sys;s=socket.socket();s.settimeout(3)\n"
                "try:\n s.connect(('127.0.0.1',int(sys.argv[1])));print('CONNECTED')\n"
                "except Exception as e:\n print('blocked',type(e).__name__)")
        res = mgr.run(iso(), py(code, srv.getsockname()[1]), owner="t")
    finally:
        srv.close()
    assert res.ok, res.stderr
    assert "blocked" in res.stdout and "CONNECTED" not in res.stdout
    assert res.enforced.get("network_blocked") is True


def test_ct_sbx_002_user_files_are_not_readable_isolated(mgr, tmp_path):
    need_isolated(mgr)
    private = tmp_path / "dot-ssh"
    private.mkdir()
    (private / "id_rsa").write_text("PRIVATE KEY", encoding="utf-8")
    code = ("import os,sys\n"
            "for p in sys.argv[1:]:\n"
            " try:\n  open(p).read() if os.path.isfile(p) else os.listdir(p);print('READ',p)\n"
            " except Exception as e:\n  print('denied',type(e).__name__)")
    repo = Path(__file__).resolve().parents[2]
    res = mgr.run(iso(), py(code, private / "id_rsa", os.path.expanduser("~"), repo / "AGENTS.md"), owner="t")
    assert res.ok, res.stderr
    assert "READ" not in res.stdout and res.stdout.count("denied") == 3


def test_ct_sbx_003_host_env_not_visible_isolated(mgr, monkeypatch):
    need_isolated(mgr)
    monkeypatch.setenv("DKP_SBX_MARKER_TOKEN", "leak-" + uuid.uuid4().hex)
    res = mgr.run(iso(), py("import os;print('DKP_SBX_MARKER_TOKEN' in os.environ)"), owner="t")
    assert res.ok, res.stderr
    assert res.stdout.strip() == "False"


def test_sbx_isolated_writes_only_inside_session(mgr, tmp_path):
    need_isolated(mgr)
    outside = tmp_path / "outside"
    outside.mkdir()
    code = ("import sys\nopen('inside.txt','w').write('ok')\n"
            "try:\n open(sys.argv[1],'w').write('x');print('WROTE')\nexcept Exception as e:\n print('denied')")
    res = mgr.run(iso(), py(code, outside / "evil.txt"), owner="t", outputs=("inside.txt",),
                  output_dest=tmp_path / "res")
    assert res.ok, res.stderr
    assert "denied" in res.stdout and not (outside / "evil.txt").exists()
    assert (tmp_path / "res" / "inside.txt").read_text() == "ok"


def test_sbx_isolated_secret_store_unreachable(mgr):
    need_isolated(mgr)
    if P.os_name() == "windows":
        target = f"DKP OS/test-sbx/{uuid.uuid4().hex}"
        assert P.win_cred_write(target, b"secret-value", "test")
        try:
            code = ("import ctypes,sys;p=ctypes.c_void_p();"
                    "print('READ' if ctypes.WinDLL('advapi32').CredReadW(ctypes.c_wchar_p(sys.argv[1]),1,0,"
                    "ctypes.byref(p)) else 'denied')")
            res = mgr.run(iso(), py(code, target), owner="t")
        finally:
            P.win_cred_delete(target)
    else:
        res = mgr.run(iso(), py("import os;print('READ' if os.path.exists('/run/user') else 'denied')"), owner="t")
    assert res.ok, res.stderr
    assert res.stdout.strip() == "denied"


def test_sbx_isolated_sessions_cannot_read_each_other(mgr):
    need_isolated(mgr)
    seen = {}

    def first():
        code = ("import os,time;open('mine.txt','w').write('A');print(os.path.abspath('mine.txt'),flush=True);"
                "time.sleep(4)")
        seen["a"] = mgr.run(iso(wall_seconds=30), py(code), owner="a")
    t = threading.Thread(target=first)
    t.start()
    deadline = time.monotonic() + 20
    path = None
    while time.monotonic() < deadline and path is None:
        for s in mgr.active():
            if s["owner"] == "a" and s["status"] == "running":
                path = True
        time.sleep(0.05)
    time.sleep(1.0)
    sessions = mgr.dir / "sessions"
    other = [p for p in sessions.iterdir()] if sessions.exists() else []
    assert other, "сеанс A не найден"
    target = other[0] / "work" / "mine.txt"
    code = ("import sys\ntry:\n print('READ', open(sys.argv[1]).read())\nexcept Exception as e:\n print('denied')")
    res = mgr.run(iso(), py(code, target), owner="b")
    t.join(30)
    assert res.ok, res.stderr
    assert "denied" in res.stdout and seen["a"].ok


def test_sbx_isolated_timeout_and_cleanup(mgr, tmp_path):
    need_isolated(mgr)
    res = mgr.run(iso(wall_seconds=2), py("import time;time.sleep(60)"), owner="t")
    assert res.status == "timeout"
    assert mgr._ledger() == {} and mgr.registry.list() == []
    if P.os_name() == "windows":   # профиль AppContainer сеанса удалён (его каталог в Packages исчез)
        name = mgr.history()[0]["container"]
        assert name.startswith("DKPOS.Sandbox.")
        packages = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages" / name.lower()
        assert not packages.exists()


# ---------------------------------------------------------------------- уровень restricted-process
def test_sbx_restricted_cannot_modify_user_files(mgr, tmp_path):
    need_level(mgr, S.RESTRICTED)
    victim = tmp_path / "user-doc.txt"
    victim.write_text("original", encoding="utf-8")
    code = ("import sys\nopen('inside.txt','w').write('ok')\n"
            "try:\n open(sys.argv[1],'w').write('x');print('WROTE')\nexcept Exception:\n print('denied')")
    prof = S.Profile("p", S.RESTRICTED, runtime=RUNTIME)
    res = mgr.run(prof, py(code, victim), owner="t", outputs=("inside.txt",), output_dest=tmp_path / "res")
    assert res.ok, res.stderr
    assert "denied" in res.stdout and victim.read_text(encoding="utf-8") == "original"
    assert (tmp_path / "res" / "inside.txt").read_text() == "ok"


def test_sbx_restricted_does_not_claim_isolation(mgr):
    need_level(mgr, S.RESTRICTED)
    cap = next(c for c in mgr.capabilities() if c.level == S.RESTRICTED and c.available)
    assert "fs_write_protected" in cap.guarantees, cap.notes      # результат пробы — в сообщении
    assert "fs_isolation" not in cap.guarantees and "no_network" not in cap.guarantees   # не заявляется
    assert not mgr.plan(S.Profile("p", S.RESTRICTED, required=("fs_isolation",))).ok

