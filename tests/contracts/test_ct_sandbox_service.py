# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Длительные сеансы песочницы (контракт 6, sandbox 1.1; S-25 §11, KL-042): канал ``dkp-module-rpc/1`` через
stdin/stdout, уведомления и запросы процесса к хосту, нарушения протокола, пределы, остановка, постоянный
каталог на запись (``Profile.writable``) с отзывом права после сеанса."""
import os
import subprocess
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
from dkpreadeditor.core.commands import CancelToken
from dkpreadeditor.core.processes import ProcessRegistry

PY = S.python_executable()
RUNTIME = S.python_runtime()
ROOT = Path(__file__).resolve().parents[2]

WORKER = r'''
import io, json, os, sys, time
inp = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8")          # протокол — UTF-8 независимо от локали
out = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="\n")
def send(m):
    out.write(json.dumps(m, ensure_ascii=False) + "\n"); out.flush()
def host(method, params):
    send({"id": "w1", "method": method, "params": params})
    for line in inp:
        m = json.loads(line)
        if m.get("id") == "w1":
            return m
for line in inp:
    m = json.loads(line)
    if "id" not in m:
        continue
    rid, meth, p = m["id"], m.get("method"), m.get("params") or {}
    if meth == "echo":
        send({"id": rid, "result": p})
    elif meth == "event":
        send({"method": "progress", "params": {"n": p["n"]}})
        send({"id": rid, "result": "ok"})
    elif meth == "fail":
        send({"id": rid, "error": {"code": "not_found", "message": "нет такого дела"}})
    elif meth == "weird":
        send({"id": rid, "error": {"code": "bogus", "message": "x"}})
    elif meth == "later":
        send({"id": rid, "error": {"code": "context_unavailable", "message": "not now"}})
    elif meth == "ask":
        send({"id": rid, "result": host("host.echo", {"x": p["x"]})})
    elif meth == "write":
        try:
            with open(p["path"], "w", encoding="utf-8") as f:
                f.write(p["text"])
            send({"id": rid, "result": True})
        except OSError as e:
            send({"id": rid, "error": {"code": "permission_denied", "message": type(e).__name__}})
    elif meth == "read":
        with open(p["path"], encoding="utf-8") as f:
            send({"id": rid, "result": f.read()})
    elif meth == "garbage":
        out.write("this is not json\n"); out.flush()
    elif meth == "huge":
        out.write("x" * p["n"]); out.flush()
    elif meth == "sleep":
        time.sleep(p["s"])
        send({"id": rid, "result": "slept"})
    elif meth == "env":
        send({"id": rid, "result": os.environ.get(p["name"])})
'''


@pytest.fixture(scope="module")
def caps():
    return S.default_backends()


@pytest.fixture
def audit(tmp_path):
    return AuditService(tmp_path / "audit", fsync=False)


@pytest.fixture
def mgr(tmp_path, caps, audit):
    m = S.SandboxManager(tmp_path / "sandbox", audit=audit, registry=ProcessRegistry(), backends=caps)
    yield m
    m.stop_all("teardown")


def need_isolated(m):
    if m.levels()[S.ISOLATED]:
        return
    reasons = "; ".join(f"{c.backend}: {c.reason}" for c in m.capabilities() if c.level == S.ISOLATED)
    if S.ISOLATED in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
        pytest.fail(f"уровень isolated обязателен в этом окружении, но недоступен: {reasons}")
    pytest.skip(f"PLATFORM: уровень isolated недоступен: {reasons}")


def native(**kw):
    kw.setdefault("wall_seconds", 120)
    return S.Profile("svc-native", S.TRUSTED, S.Limits(**kw), runtime=RUNTIME)


def iso(writable=(), **kw):
    kw.setdefault("wall_seconds", 120)
    return S.Profile("svc-isolated", S.ISOLATED, S.Limits(**kw), runtime=RUNTIME, writable=tuple(writable))


def argv():
    return [PY, "-I", "-c", WORKER]


def ops(audit):
    return [(r.operation, r.decision) for r in audit.query()]


# ---------------------------------------------------------------------- канал
def test_service_calls_events_and_host_requests(mgr, audit):
    events, asked = [], []

    def on_request(method, params):
        asked.append(method)
        if method == "host.echo":
            return {"echo": params["x"]}
        raise ContractError("permission_denied", "нет")

    svc = mgr.start_service(native(), argv(), owner="plugin:test", title="echo", on_event=lambda m, p: events.append((m, p)),
                            on_request=on_request)
    try:
        assert svc.call("echo", {"a": 1, "текст": "שלום"}) == {"a": 1, "текст": "שלום"}
        assert svc.call("event", {"n": 7}) == "ok"
        assert svc.call("ask", {"x": 5}) == {"id": "w1", "result": {"echo": 5}}
        for _ in range(100):
            if events:
                break
            time.sleep(0.02)
        assert events == [("progress", {"n": 7})] and asked == ["host.echo"]
        # параллельные вызовы из нескольких потоков
        res = {}
        ts = [threading.Thread(target=lambda i=i: res.__setitem__(i, svc.call("echo", {"i": i}))) for i in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        assert res == {i: {"i": i} for i in range(8)}
        assert any(s["id"] == svc.id for s in mgr.active())
        assert svc.describe()["service"] is True
    finally:
        status = svc.stop()
    assert status == "finished" and svc.exit_code == 0          # закрытие stdin — штатное завершение
    assert not svc.alive and not mgr.active()
    assert ("sandbox.run", "allow") in ops(audit) and ("sandbox.finish", "done") in ops(audit)
    assert not (mgr.dir / "sessions" / svc.id).exists()
    with pytest.raises(ContractError) as e:
        svc.call("echo", {})
    assert e.value.code == "unavailable" and "служба завершилась" in e.value.message


def test_service_remote_errors_keep_known_codes(mgr):
    svc = mgr.start_service(native(), argv(), owner="t")
    try:
        with pytest.raises(ContractError) as e:
            svc.call("fail")
        assert e.value.code == "not_found" and "нет такого дела" in e.value.message
        with pytest.raises(ContractError) as e:
            svc.call("weird")
        assert e.value.code == "failed" and e.value.details == {"remote": True}   # неизвестный код не проходит
        with pytest.raises(ContractError) as e:
            svc.call("later")
        # код уровня команд DKP OS: контракт — failed, сам код — в подробностях (для ошибки команды)
        assert e.value.code == "failed" and e.value.details == {"remote": True, "command_code": "context_unavailable"}
        assert svc.call("echo", {"still": "alive"}) == {"still": "alive"}
    finally:
        svc.stop()


def test_service_protocol_violation_ends_session(mgr):
    svc = mgr.start_service(native(), argv(), owner="t")
    with pytest.raises(ContractError) as e:
        svc.call("garbage", timeout=30)
    assert e.value.code == "unavailable"
    assert svc.wait(15) == "error" and "нарушение протокола" in svc.reason and "не JSON" in svc.reason


def test_service_frame_limit_ends_session(mgr):
    svc = mgr.start_service(native(), argv(), owner="t", max_frame=4096)
    with pytest.raises(ContractError):
        svc.call("huge", {"n": 100_000}, timeout=30)
    assert svc.wait(15) == "error" and "длиннее 4096" in svc.reason


def test_service_call_timeout_and_cancel(mgr):
    svc = mgr.start_service(native(), argv(), owner="t")
    try:
        with pytest.raises(ContractError) as e:
            svc.call("sleep", {"s": 1.5}, timeout=0.3)
        assert e.value.code == "unavailable" and "не ответила" in e.value.message
        tok = CancelToken()
        threading.Timer(0.2, tok.cancel).start()
        with pytest.raises(ContractError) as e:
            svc.call("sleep", {"s": 1.5}, timeout=30, token=tok)
        assert e.value.code == "cancelled"
        assert svc.call("echo", {"ok": 1}, timeout=30) == {"ok": 1}   # поздние ответы не путаются с новыми
    finally:
        svc.stop()


def test_service_lifetime_limit(mgr):
    svc = mgr.start_service(native(wall_seconds=1.0), argv(), owner="t")
    assert svc.wait(20) == "timeout" and "предел времени" in svc.reason


def test_service_stop_from_manager_and_registry(mgr):
    svc = mgr.start_service(native(), argv(), owner="t")
    assert mgr.stop(svc.id)
    assert svc.wait(15) == "cancelled"
    assert not mgr.active()


def test_service_env_is_clean(mgr, monkeypatch):
    monkeypatch.setenv("DKP_SVC_SECRET_PROBE", "host-value")
    svc = mgr.start_service(native(), argv(), owner="t")
    try:
        assert svc.call("env", {"name": "DKP_SVC_SECRET_PROBE"}) is None
    finally:
        svc.stop()


def test_service_refused_without_downgrade(tmp_path, audit):
    m = S.SandboxManager(tmp_path / "sb", audit=audit, backends=[S.TrustedNativeBackend()])
    with pytest.raises(ContractError) as e:
        m.start_service(iso(), argv(), owner="t")
    assert e.value.code == "unavailable" and "понижение уровня запрещено" in e.value.message
    assert ("sandbox.refuse", "deny") in ops(audit)


def test_scoped_sandbox_never_grants_host_dirs(mgr, tmp_path):
    port = S.ScopedSandbox(mgr, "plugin:x", allowed_roots=(tmp_path,))
    with pytest.raises(ContractError) as e:
        port.run(iso(writable=(tmp_path,)), argv())
    assert e.value.code == "permission_denied"


def test_scoped_sandbox_runtime_only_python_and_module_code(mgr, tmp_path):
    """DKP-DEV-011 (red-team): «среда исполнения» модуля — только среда Python DKP OS и код самого модуля;
    иначе через ``runtime`` модуль открывал бы на чтение любые каталоги хоста (документы, профили)."""
    code = tmp_path / "module-code"
    code.mkdir()
    docs = tmp_path / "user-documents"
    docs.mkdir()
    port = S.ScopedSandbox(mgr, "plugin:x", allowed_roots=(tmp_path / "data",), code_roots=(code,))
    with pytest.raises(ContractError) as e:
        port.run(S.Profile("p", S.ISOLATED, runtime=S.python_runtime() + (str(docs),)), argv())
    assert e.value.code == "permission_denied" and "среды исполнения" in e.value.message
    port._check(S.Profile("p", S.ISOLATED, runtime=S.python_runtime() + (str(code),)))   # допустимо


def test_service_empty_command_rejected(mgr):
    with pytest.raises(ContractError):
        mgr.start_service(native(), [], owner="t")


# ---------------------------------------------------------------------- isolated: постоянный каталог модуля
def _container_aces(path) -> list[str]:
    out = subprocess.run(["icacls", str(path)], capture_output=True, text=True, errors="replace",
                         creationflags=P.popen_flags()).stdout
    return [line for line in out.splitlines() if "S-1-15-2-" in line]


def test_service_isolated_state_dir_persists_and_nothing_else_is_writable(mgr, tmp_path):
    need_isolated(mgr)
    state = tmp_path / "module-state"
    state.mkdir()
    outside = tmp_path / "outside.txt"
    host_file = ROOT / "tests" / f".sbx-escape-{uuid.uuid4().hex}.txt"       # каталог хоста вне /tmp, сеансу не выдан
    svc = mgr.start_service(iso(writable=(state,)), argv(), owner="plugin:t", title="state")
    try:
        assert svc.level == S.ISOLATED
        assert svc.call("write", {"path": str(state / "case.json"), "text": "данные"}, timeout=60) is True
        with pytest.raises(ContractError) as e:
            svc.call("write", {"path": str(host_file), "text": "x"}, timeout=60)
        assert e.value.code == "permission_denied"
        # рядом с выданным каталогом: AppContainer и Landlock отказывают, а у bubblewrap /tmp сеанса — собственный
        # tmpfs, и запись остаётся в нём; до диска хоста она не доходит ни в одном случае
        try:
            svc.call("write", {"path": str(outside), "text": "x"}, timeout=60)
        except ContractError as e2:
            assert e2.code == "permission_denied"
    finally:
        assert svc.stop() == "finished"
        escaped = host_file.exists()
        host_file.unlink(missing_ok=True)
    assert not escaped
    assert (state / "case.json").read_text(encoding="utf-8") == "данные" and not outside.exists()
    if sys.platform == "win32":
        assert _container_aces(state) == []                          # право контейнера снято при уборке
    svc2 = mgr.start_service(iso(writable=(state,)), argv(), owner="plugin:t", title="state-2")
    try:
        assert svc2.call("read", {"path": str(state / "case.json")}, timeout=60) == "данные"
    finally:
        svc2.stop()


def test_service_isolated_without_writable_cannot_touch_state(mgr, tmp_path):
    need_isolated(mgr)
    state = tmp_path / "module-state"
    state.mkdir()
    svc = mgr.start_service(iso(), argv(), owner="plugin:t")
    try:
        with pytest.raises(ContractError):
            svc.call("write", {"path": str(state / "x.txt"), "text": "x"}, timeout=60)
    finally:
        svc.stop()
    assert not (state / "x.txt").exists()
