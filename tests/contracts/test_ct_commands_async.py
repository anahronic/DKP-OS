# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контракт 1 «Command Registry» 1.1: длительная часть команды (``Work``) и неблокирующее ``submit`` через
общий планировщик (S-22 §2); CT-CMD-002…005."""
import sys
import threading
import time

import pytest

from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.commands import Caller, Command, CommandError, CommandRegistry, Work
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.schema import object_schema
from dkpreadeditor.core.tasks import Budget, TaskScheduler


@pytest.fixture
def env(tmp_path):
    bus = EventBus()
    posted = []
    lock = threading.Lock()

    def dispatcher(fn):
        with lock:
            posted.append(fn)

    def pump(timeout=10.0, until=None):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with lock:
                items = list(posted)
                posted.clear()
            for fn in items:
                fn()
            if until is not None and until():
                return True
            time.sleep(0.01)
        return until() if until else True
    sched = TaskScheduler(workers=2, reserve=1, bus=bus, dispatcher=dispatcher)
    reg = CommandRegistry(bus)
    reg.scheduler = sched
    reg.audit = AuditService(tmp_path / "audit", fsync=False)
    yield reg, sched, pump, bus
    sched.shutdown()


def slow_cmd(reg, seconds=0.2):
    main = threading.get_ident()
    seen = {}

    def handler(ctx, p):
        seen["handler"] = threading.get_ident()

        def run(tctx):
            seen["run"] = threading.get_ident()
            r = tctx.run_process([sys.executable, "-c", f"import time; time.sleep({seconds}); print('ok')"])
            return r.stdout.decode().strip()

        def then(value):
            seen["then"] = threading.get_ident()
            return value + "!"
        return Work(run, then, title="slow")
    reg.register(Command("test.slow", "Slow", handler, permissions={"read"}, result={"type": "string"},
                         cancellable=True))
    return main, seen


def test_execute_runs_work_inline(env):
    reg, _, _, _ = env
    main, seen = slow_cmd(reg, 0.05)
    assert reg.execute("test.slow") == "ok!"
    assert seen["run"] == main and seen["then"] == main


def test_submit_does_not_block_and_finishes_in_ui_thread(env):
    reg, sched, pump, bus = env
    main, seen = slow_cmd(reg, 0.5)
    done, events = [], []
    bus.subscribe("command.*", lambda e: events.append((e.name, e.correlation_id)))
    t0 = time.monotonic()
    tid = reg.submit("test.slow", caller=Caller("agent", "claude", permissions={"read"}),
                     on_done=lambda ok, v: done.append((ok, v, threading.get_ident())), correlation_id="mcp-1")
    assert tid and time.monotonic() - t0 < 0.4 and done == []     # вызов вернулся сразу
    assert sched.status(tid).ai and sched.status(tid).owner == "agent:claude"
    assert pump(until=lambda: done)
    ok, value, thread = done[0]
    assert ok and value == "ok!" and thread == main
    assert seen["run"] != main and seen["handler"] == main and seen["then"] == main
    assert events == [("command.executed", "mcp-1")]
    assert [r.decision for r in reg.audit.query(correlation_id="mcp-1") if r.operation == "command.execute"] == \
        ["allow", "done"]


def test_submit_quick_command_completes_immediately(env):
    reg, _, _, _ = env
    reg.register(Command("test.quick", "Quick", lambda c, p: 5))
    done = []
    assert reg.submit("test.quick", on_done=lambda ok, v: done.append((ok, v))) is None
    assert done == [(True, 5)]


def test_ct_cmd_002_invalid_params(env):
    reg, _, _, _ = env
    reg.register(Command("test.p", "P", lambda c, p: 1, params=object_schema({"n": {"type": "integer"}},
                                                                             required=["n"])))
    done = []
    reg.submit("test.p", {"n": "x"}, on_done=lambda ok, v: done.append(v))
    assert isinstance(done[0], CommandError) and done[0].code == "invalid_params"


def test_ct_cmd_003_agent_rights_checked(env):
    reg, _, _, _ = env
    main, _ = slow_cmd(reg)
    done = []
    reg.submit("test.slow", caller=Caller("agent", "claude"), on_done=lambda ok, v: done.append(v))
    assert done[0].code == "permission_denied"


def test_ct_cmd_004_handler_error_does_not_break_registry(env):
    reg, _, pump, _ = env
    reg.register(Command("test.boom", "Boom", lambda c, p: Work(lambda t: 1 / 0)))
    done = []
    reg.submit("test.boom", on_done=lambda ok, v: done.append((ok, v)))
    assert pump(until=lambda: done)
    assert done[0][0] is False and done[0][1].code == "failed"
    reg.register(Command("test.ok", "Ok", lambda c, p: 1))
    assert reg.execute("test.ok") == 1


def test_ct_cmd_005_cancel_long_operation(env):
    reg, sched, pump, _ = env
    main, _ = slow_cmd(reg, 30)
    done = []
    tid = reg.submit("test.slow", on_done=lambda ok, v: done.append((ok, v)))
    time.sleep(0.3)
    t0 = time.monotonic()
    assert sched.cancel(tid)
    assert pump(until=lambda: done)
    assert time.monotonic() - t0 < 10
    assert done[0][0] is False and done[0][1].code == "cancelled"


def test_budget_exceeded_code(env):
    reg, _, pump, _ = env
    slow_cmd(reg, 30)
    done = []
    reg.submit("test.slow", on_done=lambda ok, v: done.append(v), budget=Budget(wall_seconds=0.5))
    assert pump(until=lambda: done, timeout=20)
    assert done[0].code == "budget_exceeded"


def test_parallel_agents_calls_are_independent(env):
    """Несколько агентов одновременно: вызовы не блокируют друг друга, каждый получает свой результат."""
    reg, sched, pump, _ = env
    reg.register(Command("test.echo", "Echo", lambda c, p: Work(lambda t: (time.sleep(0.3), p["v"])[1]),
                         params=object_schema({"v": {"type": "string"}}), permissions={"read"}))
    done = {}
    t0 = time.monotonic()
    for agent in ("claude", "codex", "claude2"):
        reg.submit("test.echo", {"v": agent}, caller=Caller("agent", agent, permissions={"read"}),
                   on_done=lambda ok, v, a=agent: done.__setitem__(a, v))
    assert pump(until=lambda: len(done) == 3, timeout=10)
    assert done == {"claude": "claude", "codex": "codex", "claude2": "claude2"}
    assert time.monotonic() - t0 < 1.5      # выполнялись параллельно (по 0.3 с; 2 потока)


# ---------------------------------------------------------------------- QA-002-001: граница «проверено → начато»
def test_qa_002_001_revoked_before_background_start_does_not_run(tmp_path):
    bus = EventBus()
    posted = []
    sched = TaskScheduler(workers=1, reserve=0, bus=bus, dispatcher=posted.append)
    reg = CommandRegistry(bus)
    reg.scheduler = sched
    release = threading.Event()
    ran = []
    reg.register(Command("test.block", "Block", lambda c, p: Work(lambda t: release.wait(10))))
    reg.register(Command("test.guarded", "Guarded", lambda c, p: Work(lambda t: ran.append(1) or "ran")))
    allowed = {"ok": True}
    done = []
    try:
        reg.submit("test.block", on_done=lambda ok, v: None)                      # занимает единственный поток
        tid = reg.submit("test.guarded", on_done=lambda ok, v: done.append((ok, v)),
                         guard=lambda: "" if allowed["ok"] else "разрешение отозвано")
        assert sched.status(tid).state == "queued"
        allowed["ok"] = False                                                      # отзыв, пока задача в очереди
        release.set()
        sched.wait(tid, 10)
        deadline = time.monotonic() + 10
        while not done and time.monotonic() < deadline:
            for fn in list(posted):
                posted.remove(fn)
                fn()
            time.sleep(0.01)
        assert ran == [] and done[0][0] is False and done[0][1].code == "permission_denied"
    finally:
        sched.shutdown()


def test_qa_002_001_cancel_pending_operation(tmp_path):
    bus = EventBus()
    sched = TaskScheduler(workers=1, reserve=0, bus=bus)
    reg = CommandRegistry(bus)
    reg.scheduler = sched
    release = threading.Event()
    ran = []
    reg.register(Command("test.block", "Block", lambda c, p: Work(lambda t: release.wait(10))))
    reg.register(Command("test.later", "Later", lambda c, p: Work(lambda t: ran.append(1))))
    done = []
    try:
        reg.submit("test.block", on_done=lambda ok, v: None)
        tid = reg.submit("test.later", on_done=lambda ok, v: done.append((ok, v)))
        assert sched.cancel(tid) and sched.status(tid).state == "cancelled"
        release.set()
        time.sleep(0.2)
        sched.drain()
        assert ran == [] and done and done[0][1].code == "cancelled"
    finally:
        sched.shutdown()
