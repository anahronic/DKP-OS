# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контракт 2 «Event Bus» 1.1 (A3): CT-EVT-001…003, 005; события без потерь при параллельной работе;
корректный correlation_id (S-21 §6)."""
import queue
import threading

import pytest

from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.commands import Command, CommandRegistry
from dkpreadeditor.core.events import EventBus, correlation, current_correlation


def test_ct_evt_001_envelope_is_filled():
    bus = EventBus()
    ev = bus.publish("document.opened", {"path": "a"}, source="shell", schema="document.opened/1")
    assert len(ev.id) == 32 and ev.ts > 0 and ev.source == "shell" and ev.schema == "document.opened/1"
    assert ev.correlation_id == ""
    ids = {bus.publish("x.y").id for _ in range(200)}
    assert len(ids) == 200


def test_ct_evt_002_foreign_namespace_is_rejected():
    bus = EventBus()
    ce = bus.scoped(("ce",), source="ce")
    got = []
    bus.subscribe("*", got.append)
    ce.publish("ce.contribution.submitted", {"id": "1"})
    for name in ("document.opened", "cex.a", "ace.job.done", "ce"):
        with pytest.raises(ContractError) as e:
            ce.publish(name)
        assert e.value.code == "permission_denied"
    assert [e.name for e in got] == ["ce.contribution.submitted"] and got[0].source == "ce"


def test_ct_evt_003_subscriber_error_is_isolated():
    bus = EventBus()
    got = []
    bus.subscribe("a.*", lambda e: 1 / 0)
    bus.subscribe("a.*", got.append)
    bus.publish("a.b")
    assert len(got) == 1 and bus.errors and "ZeroDivisionError" in bus.errors[-1].error


def test_ct_evt_005_closing_subsystem_unsubscribes():
    bus = EventBus()
    ce = bus.scoped(("ce",), source="ce")
    got = []
    ce.subscribe("document.*", got.append)
    bus.publish("document.opened")
    ce.close()
    bus.publish("document.opened")
    assert len(got) == 1
    with pytest.raises(ContractError) as e:
        ce.publish("ce.x")
    assert e.value.code == "unavailable"


def test_no_lost_events_under_concurrency_with_dispatcher():
    """Публикация из многих потоков: каждое событие доставлено ровно один раз и в потоке владельца,
    порядок одного издателя сохраняется."""
    bus = EventBus()
    posted = queue.Queue()
    bus.set_dispatcher(posted.put)   # поток теста — владелец шины
    owner = threading.get_ident()
    got, threads_seen = [], set()

    def handler(e):
        threads_seen.add(threading.get_ident())
        got.append((e.data["t"], e.data["n"]))
    bus.subscribe("load.*", handler)
    N, M = 8, 250
    workers = [threading.Thread(target=lambda t=t: [bus.publish("load.tick", {"t": t, "n": n}) for n in range(M)])
               for t in range(N)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    while not posted.empty():
        posted.get()()
    assert len(got) == N * M and len(set(got)) == N * M
    assert threads_seen == {owner}
    for t in range(N):
        seq = [n for tt, n in got if tt == t]
        assert seq == list(range(M))
    assert bus.published == N * M


def test_publish_in_owner_thread_is_synchronous_even_with_dispatcher():
    bus = EventBus()
    bus.set_dispatcher(lambda fn: pytest.fail("доставка в своём потоке не должна откладываться"))
    got = []
    bus.subscribe("a.b", got.append)
    bus.publish("a.b")
    assert len(got) == 1


def test_correlation_id_flows_from_command_to_events():
    bus = EventBus()
    reg = CommandRegistry(bus)
    seen = {}

    def handler(ctx, p):
        seen["inside"] = current_correlation()
        bus.publish("test.inner")
        return True
    reg.register(Command("test.run", "Run", handler))
    events = []
    bus.subscribe("*", events.append)
    reg.execute("test.run", correlation_id="cid-1")
    assert seen["inside"] == "cid-1"
    assert {e.name: e.correlation_id for e in events} == {"test.inner": "cid-1", "command.executed": "cid-1"}
    assert reg.journal[-1].correlation_id == "cid-1"
    # без явного идентификатора — новый, общий для всех событий вызова
    events.clear()
    reg.execute("test.run")
    cids = {e.correlation_id for e in events}
    assert len(cids) == 1 and len(cids.pop()) == 32
    # вложенный контекст наследуется
    events.clear()
    with correlation("outer"):
        reg.execute("test.run")
    assert {e.correlation_id for e in events} == {"outer"}
    assert current_correlation() == ""
