# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.01 — шина событий."""
import threading

import pytest

from dkpreadeditor.core.events import BUS, Event, EventBus


def test_exact_and_wildcard_subscriptions():
    bus = EventBus()
    got = []
    bus.subscribe("document.opened", lambda e: got.append(("exact", e.name)))
    bus.subscribe("document.*", lambda e: got.append(("prefix", e.name)))
    bus.subscribe("*", lambda e: got.append(("all", e.name)))
    bus.publish("document.opened", {"path": "a.pdf"})
    bus.publish("tab.activated")
    assert got == [("exact", "document.opened"), ("prefix", "document.opened"), ("all", "document.opened"),
                   ("all", "tab.activated")]


def test_event_payload_is_copied_and_timestamped():
    bus = EventBus()
    data = {"path": "x"}
    seen = []
    bus.subscribe("*", seen.append)
    ev = bus.publish("document.saved", data, source="test")
    data["path"] = "changed"
    assert isinstance(ev, Event) and ev.data == {"path": "x"} and ev.source == "test" and ev.ts > 0
    assert seen == [ev]
    assert bus.recent[-1] is ev


def test_failing_subscriber_does_not_break_others():
    bus = EventBus()
    got = []

    def bad(_):
        raise RuntimeError("boom")

    bus.subscribe("x.y", bad)
    bus.subscribe("x.y", lambda e: got.append(e.name))
    bus.publish("x.y")
    assert got == ["x.y"]
    assert len(bus.errors) == 1 and "boom" in bus.errors[0].error


def test_unsubscribe_and_context_manager():
    bus = EventBus()
    got = []
    sub = bus.subscribe("a.b", got.append)
    sub.cancel()
    with bus.subscribe("a.b", got.append):
        bus.publish("a.b")
    bus.publish("a.b")
    assert len(got) == 1


def test_unsubscribe_during_delivery():
    bus = EventBus()
    got = []
    subs = []

    def first(e):
        got.append("first")
        subs[1].cancel()

    subs.append(bus.subscribe("e.v", first))
    subs.append(bus.subscribe("e.v", lambda e: got.append("second")))
    bus.publish("e.v")
    assert got == ["first"]


@pytest.mark.parametrize("bad", ["", "Document.Opened", "a b", ".x", "x.", "событие"])
def test_invalid_event_names(bad):
    with pytest.raises(ValueError):
        EventBus().publish(bad)


def test_recent_is_bounded():
    bus = EventBus(keep_recent=3)
    for k in range(5):
        bus.publish(f"e.n{k}")
    assert [e.name for e in bus.recent] == ["e.n2", "e.n3", "e.n4"]


def test_thread_safety_of_subscribe_publish():
    bus = EventBus()
    count = []
    lock = threading.Lock()

    def h(_):
        with lock:
            count.append(1)

    def worker():
        for _ in range(100):
            s = bus.subscribe("t.x", h)
            bus.publish("t.x")
            s.cancel()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(count) >= 400
    assert bus.subscribers("t.x") == []


def test_global_bus_exists():
    assert isinstance(BUS, EventBus)


def test_core_does_not_import_qt():
    import ast
    from pathlib import Path
    core = Path(__file__).resolve().parents[2] / "dkpreadeditor" / "core"
    for py in core.glob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            assert not any(n.startswith("PySide6") for n in names), f"{py.name} импортирует Qt"
