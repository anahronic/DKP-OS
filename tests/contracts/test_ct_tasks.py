# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контракт 8 «Task Scheduler» (A6): CT-TSK-001…005; ограничение ресурсов; отсутствие процессов-сирот
после отмены и аварийного завершения (S-21 §6, S-22 §2, §4)."""
import dataclasses
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from dkpreadeditor.core import platform as P
from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.processes import ManagedProcess, ProcessRegistry
from dkpreadeditor.core.tasks import Budget, Priority, TaskContext, TaskScheduler, TaskSpec

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TREE = str(HERE / "proc_tree.py")


def wait_for(pred, timeout=15.0, step=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(step)
    return pred()


def pids_in(pidfile):
    try:
        return [int(x) for x in Path(pidfile).read_text(encoding="ascii").split()]
    except OSError:
        return []


def all_dead(pids):
    return all(P.process_start_time(p) is None for p in pids)


@pytest.fixture
def sched(tmp_path):
    s = TaskScheduler(workers=3, reserve=1, bus=EventBus(), processes=ProcessRegistry(tmp_path / "ledger.json"))
    yield s
    s.shutdown(timeout=10)


def spec(**kw):
    kw.setdefault("kind", "test")
    kw.setdefault("owner", "test")
    kw.setdefault("title", "t")
    return TaskSpec(**kw)


def test_run_process_captures_output(sched):
    tid = sched.submit(spec(), lambda ctx: ctx.run_process([sys.executable, "-c", "import sys; print('hi'); "
                                                            "sys.stderr.write('err'); sys.exit(3)"]))
    st = sched.wait(tid, 30)
    assert st.state == "done"
    sched.drain()
    res = sched._tasks[tid].result
    assert res.returncode == 3 and res.stdout.strip() == b"hi" and res.stderr == b"err"


def test_ct_tsk_001_cancel_kills_process_tree(sched, tmp_path):
    pidfile = tmp_path / "pids.txt"
    tid = sched.submit(spec(ai=True), lambda ctx: ctx.run_process([sys.executable, TREE, str(pidfile), "2"]))
    assert wait_for(lambda: len(pids_in(pidfile)) == 3), "дерево процессов не запустилось"
    pids = pids_in(pidfile)
    assert sched.cancel(tid)
    st = sched.wait(tid, 20)
    assert st.state == "cancelled"
    assert wait_for(lambda: all_dead(pids), 10), f"остались процессы: {[p for p in pids if P.process_start_time(p)]}"
    assert sched.processes.list() == []


def test_ct_tsk_002_wall_budget_interrupts(sched, tmp_path):
    pidfile = tmp_path / "pids.txt"
    t0 = time.monotonic()
    tid = sched.submit(spec(budget=Budget(wall_seconds=1.5)),
                       lambda ctx: ctx.run_process([sys.executable, TREE, str(pidfile), "1"]))
    st = sched.wait(tid, 30)
    assert st.state == "budget_exceeded" and st.error_code == "budget_exceeded"
    assert time.monotonic() - t0 < 15
    pids = pids_in(pidfile)
    assert pids and wait_for(lambda: all_dead(pids), 10)


def test_budget_also_stops_pure_python_work_that_checks_token(sched):
    def work(ctx):
        while True:
            ctx.check()
            time.sleep(0.02)
    tid = sched.submit(spec(budget=Budget(wall_seconds=0.3)), work)
    assert sched.wait(tid, 10).state == "budget_exceeded"


def test_ct_tsk_003_result_delivered_in_ui_thread(tmp_path):
    posted = []
    lock = threading.Lock()

    def dispatcher(fn):
        with lock:
            posted.append(fn)
    bus = EventBus()
    s = TaskScheduler(workers=2, reserve=1, bus=bus, dispatcher=dispatcher)
    main = threading.get_ident()
    got, events = [], []
    bus.subscribe("task.*", lambda e: events.append((e.name, threading.get_ident(), e.correlation_id)))
    tid = s.submit(spec(correlation_id="c-42"), lambda ctx: threading.get_ident(),
                   on_done=lambda st, value: got.append((st.state, value, threading.get_ident())))
    s.wait(tid, 10)
    assert got == []   # пока поток интерфейса не обработал очередь — ничего не вызвано
    wait_for(lambda: len(posted) >= 2, 5)
    with lock:
        items = list(posted)
    for fn in items:
        fn()
    state, worker_thread, called_in = got[0]
    assert state == "done" and worker_thread != main and called_in == main
    assert [n for n, _, _ in events] == ["task.started", "task.finished"]
    assert all(t == main and c == "c-42" for _, t, c in events)
    s.shutdown()


def test_ct_tsk_004_interactive_not_starved_by_background(tmp_path):
    s = TaskScheduler(workers=2, reserve=1, bus=EventBus())
    release = threading.Event()
    started = []

    def blocker(name):
        def w(ctx):
            started.append(name)
            while not release.is_set():
                ctx.check()
                time.sleep(0.01)
        return w
    b1 = s.submit(spec(priority=Priority.BACKGROUND), blocker("bg1"))
    b2 = s.submit(spec(priority=Priority.IDLE), blocker("bg2"))
    assert wait_for(lambda: "bg1" in started, 5)
    time.sleep(0.3)
    assert s.status(b2).state == "queued"      # резерв: фоновые занимают не больше workers - reserve
    i1 = s.submit(spec(priority=Priority.INTERACTIVE), lambda ctx: "ok")
    assert s.wait(i1, 5).state == "done"
    assert s.status(b2).state == "queued"
    release.set()
    assert s.wait(b1, 5).state == "done" and s.wait(b2, 5).state == "done"
    s.shutdown()


def test_ct_tsk_005_spec_is_immutable():
    sp = spec(budget=Budget(wall_seconds=5))
    with pytest.raises(dataclasses.FrozenInstanceError):
        sp.owner = "x"
    with pytest.raises(dataclasses.FrozenInstanceError):
        sp.budget.wall_seconds = 99
    with pytest.raises(ValueError):
        Budget(wall_seconds=-1)
    with pytest.raises(ValueError):
        Budget(cpu_share=2)


def test_unenforced_budget_is_refused(sched):
    with pytest.raises(ContractError) as e:
        sched.submit(spec(budget=Budget(disk_mb=10)), lambda ctx: None)
    assert e.value.code == "unavailable"


ALLOC = "import sys; b = bytearray(600 * 1024 * 1024); b[-1] = 1; print('allocated')"


def test_memory_budget_limits_child_processes(sched):
    """Предел памяти действует во время работы: без предела выделение проходит, с пределом — нет."""
    free = sched.submit(spec(), lambda ctx: ctx.run_process([sys.executable, "-c", ALLOC]))
    st = sched.wait(free, 60)
    assert st.state == "done"
    res = sched._tasks[free].result
    if res.returncode != 0:
        pytest.skip("PLATFORM: машине не хватает памяти для контрольного выделения 600 МБ")
    limited = sched.submit(spec(budget=Budget(memory_mb=200)),
                           lambda ctx: ctx.run_process([sys.executable, "-c", ALLOC]))
    assert sched.wait(limited, 60).state == "done"
    res = sched._tasks[limited].result
    assert res.returncode != 0 and b"allocated" not in res.stdout


def test_cancel_queued_task(tmp_path):
    s = TaskScheduler(workers=1, reserve=0, bus=EventBus())
    release = threading.Event()
    a = s.submit(spec(), lambda ctx: release.wait(5))
    b = s.submit(spec(), lambda ctx: "never")
    assert s.cancel(b) and s.status(b).state == "cancelled"
    release.set()
    assert s.wait(a, 5).state == "done"
    s.drain()
    s.shutdown()


def test_failure_in_work_does_not_break_scheduler(sched):
    bad = sched.submit(spec(), lambda ctx: 1 / 0)
    st = sched.wait(bad, 5)
    assert st.state == "failed" and "ZeroDivisionError" in st.error
    ok = sched.submit(spec(), lambda ctx: 7)
    assert sched.wait(ok, 5).state == "done"


def test_cancel_where_selects_ai_tasks(sched):
    release = threading.Event()

    def w(ctx):
        while not release.is_set():
            ctx.check()
            time.sleep(0.01)
    ai = sched.submit(spec(ai=True, owner="agent:claude"), w)
    user = sched.submit(spec(owner="user"), w)
    assert wait_for(lambda: sched.status(ai).state == "running" and sched.status(user).state == "running", 5)
    assert sched.cancel_where(lambda st: st.ai) == [ai]
    assert sched.wait(ai, 5).state == "cancelled"
    assert sched.status(user).state == "running"
    release.set()
    assert sched.wait(user, 5).state == "done"


def test_inline_context_runs_in_current_thread(tmp_path):
    ctx = TaskContext.inline()
    r = ctx.run_process([sys.executable, "-c", "print(42)"])
    assert r.returncode == 0 and r.stdout.strip() == b"42"


CRASH = """
import os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
from dkpreadeditor.core.processes import ManagedProcess, ProcessRegistry
reg = ProcessRegistry(sys.argv[2])
ManagedProcess.start([sys.executable, sys.argv[3], sys.argv[4], "2"], registry=reg, owner="agent:x", ai=True)
kw = {"start_new_session": True} if os.name != "nt" else {}
adopted = subprocess.Popen([sys.executable, sys.argv[3], sys.argv[5], "1"], **kw)
reg.adopt(adopted.pid, owner="agent:y", ai=True, pgid=adopted.pid if os.name != "nt" else None)
deadline = time.time() + 20
while time.time() < deadline:
    n = sum(len(open(f).read().split()) for f in (sys.argv[4], sys.argv[5]) if os.path.exists(f))
    if n >= 5:
        break
    time.sleep(0.05)
os._exit(9)
"""


def test_crash_recovery_leaves_no_orphans(tmp_path):
    """DKP OS завершается аварийно с работающими управляемыми и принятыми процессами; после
    восстановления при следующем запуске ни один из них не работает."""
    ledger = tmp_path / "processes.json"
    f1, f2 = tmp_path / "managed.txt", tmp_path / "adopted.txt"
    script = tmp_path / "crash.py"
    script.write_text(CRASH, encoding="utf-8")
    r = subprocess.run([sys.executable, str(script), str(ROOT), str(ledger), TREE, str(f1), str(f2)], timeout=60)
    assert r.returncode == 9
    pids = pids_in(f1) + pids_in(f2)
    assert len(pids) == 5
    ProcessRegistry.recover(ledger)
    assert wait_for(lambda: all_dead(pids), 15), f"остались: {[p for p in pids if P.process_start_time(p)]}"


def test_recover_skips_live_session_and_reused_pids(tmp_path):
    import json
    import os
    ledger = tmp_path / "processes.json"
    me = {"pid": os.getpid(), "start": P.process_start_time(os.getpid())}
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        ledger.write_text(json.dumps({"session": me, "processes": [
            {"pid": child.pid, "start_time": P.process_start_time(child.pid), "pgid": None}]}), encoding="utf-8")
        assert ProcessRegistry.recover(ledger) == []              # сеанс жив — не трогаем
        ledger.write_text(json.dumps({"session": {"pid": 0, "start": 1}, "processes": [
            {"pid": child.pid, "start_time": 12345, "pgid": None}]}), encoding="utf-8")
        assert ProcessRegistry.recover(ledger) == []              # PID переиспользован — не трогаем
        assert child.poll() is None
    finally:
        child.kill()
        child.wait()


def test_ct_tsk_006_module_service_process_through_tasks_port(sched, tmp_path):
    """Контракт 8, 1.1 (ACE-P01): служебный процесс модуля запускает DKP OS через порт ``tasks``: учёт от имени
    модуля с признаком ИИ, дерево процессов под управлением; отключение модуля завершает дерево и снимает учёт;
    чужие процессы порт не видит и не трогает."""
    from dkpreadeditor.core.host import ScopedTasks
    pidfile = tmp_path / "p.txt"
    port = ScopedTasks(sched, "plugin:m")
    other = ManagedProcess.start([sys.executable, "-c", "import time; time.sleep(60)"], registry=sched.processes,
                                 owner="plugin:other")
    try:
        with pytest.raises(ContractError):
            port.start_process("python")                                  # только список аргументов
        mp = port.start_process([sys.executable, TREE, str(pidfile), "2"], title="служебный", ai=True)
        assert wait_for(lambda: len(pids_in(pidfile)) == 3)
        [own] = port.processes()
        assert own["owner"] == "plugin:m" and own["ai"] and own["title"] == "служебный" and own["pid"] == mp.pid
        assert [e.owner for e in sched.processes.list(ai=True)] == ["plugin:m"]   # для agent.stop_all
        port.close()                                                       # отключение модуля
        pids = pids_in(pidfile)
        assert wait_for(lambda: all_dead(pids), 10), f"остались: {[p for p in pids if P.process_start_time(p)]}"
        assert [e.owner for e in sched.processes.list()] == ["plugin:other"] and other.popen.poll() is None
        with pytest.raises(ContractError):
            port.start_process([sys.executable, "-c", "pass"])
    finally:
        other.kill_tree(grace=0.5)
        other.popen.wait(5)
        other.close()


def test_managed_process_kill_tree_directly(tmp_path):
    pidfile = tmp_path / "p.txt"
    reg = ProcessRegistry()
    proc = ManagedProcess.start([sys.executable, TREE, str(pidfile), "2"], registry=reg, owner="t")
    assert wait_for(lambda: len(pids_in(pidfile)) == 3)
    assert proc.alive_tree()
    proc.kill_tree()
    pids = pids_in(pidfile)
    assert wait_for(lambda: all_dead(pids), 10)
    proc.popen.wait(5)
    proc.close()
    assert reg.list() == []
