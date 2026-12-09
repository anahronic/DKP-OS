# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.02 — реестр команд и проверка параметров."""
import json
import threading

import pytest

from dkpreadeditor.core.commands import (Caller, CancelToken, Cancelled, Command, CommandError, CommandRegistry,
                                        USER)
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.schema import SchemaError, object_schema, validate


@pytest.fixture
def reg():
    return CommandRegistry(bus=EventBus())


def add(reg, id="doc.rotate", handler=None, **kw):
    kw.setdefault("params", object_schema({"degrees": {"type": "integer", "enum": [90, 180, 270], "default": 90},
                                           "pages": {"type": "array", "items": {"type": "integer", "minimum": 0}}}))
    return reg.register(Command(id, "Повернуть", handler or (lambda ctx, p: p), **kw))


# ------------------------------------------------------------------ схемы
def test_schema_defaults_and_types():
    s = object_schema({"n": {"type": "integer", "minimum": 1, "default": 5}, "s": {"type": "string"}}, required=["s"])
    assert validate({"s": "x"}, s) == {"s": "x", "n": 5}
    with pytest.raises(SchemaError, match="обязательный"):
        validate({}, s)
    with pytest.raises(SchemaError, match="тип"):
        validate({"s": 1}, s)
    with pytest.raises(SchemaError, match="минимума"):
        validate({"s": "x", "n": 0}, s)
    with pytest.raises(SchemaError, match="неизвестные"):
        validate({"s": "x", "zzz": 1}, s)
    assert validate(True, {"type": "boolean"}) is True
    with pytest.raises(SchemaError):
        validate(True, {"type": "integer"})  # bool — не целое число


def test_type_union_works_in_registered_command(reg):
    """Список типов (``["integer", "null"]``) действует и после регистрации, когда схема заморожена (список —
    кортеж)."""
    add(reg, "doc.seeded", params=object_schema({"seed": {"type": ["integer", "null"], "default": None}}))
    assert reg.execute("doc.seeded", {}) == {"seed": None}
    assert reg.execute("doc.seeded", {"seed": 3}) == {"seed": 3}
    with pytest.raises(CommandError) as err:
        reg.execute("doc.seeded", {"seed": "3"})
    assert err.value.code == "invalid_params"


# ------------------------------------------------------------------ регистрация
def test_register_and_describe(reg):
    add(reg, permissions={"write"}, undoable=True, side_effects="меняет страницы", category="pdf")
    d = reg.get("doc.rotate").describe()
    assert d["permissions"] == ["write"] and d["undoable"] and d["category"] == "pdf"
    json.dumps(reg.describe())  # описание сериализуемо
    with pytest.raises(ValueError, match="уже"):
        add(reg)


@pytest.mark.parametrize("bad", ["save", "File.Save", "file..save", "file.save!", "1file.save"])
def test_invalid_ids(bad):
    with pytest.raises(ValueError):
        Command(bad, "x", lambda c, p: None)


def test_unknown_permission_rejected():
    with pytest.raises(ValueError):
        Command("a.b", "x", lambda c, p: None, permissions={"root"})


def test_decorator(reg):
    @reg.command("app.ping", "Пинг", result={"type": "string"})
    def ping(ctx, p):
        return "pong"

    assert reg.execute("app.ping") == "pong"


# ------------------------------------------------------------------ выполнение
def test_execute_validates_and_fills_defaults(reg):
    add(reg)
    assert reg.execute("doc.rotate", {"pages": [0, 2]}) == {"pages": [0, 2], "degrees": 90}
    with pytest.raises(CommandError) as e:
        reg.execute("doc.rotate", {"degrees": 45})
    assert e.value.code == "invalid_params"


def test_unknown_command(reg):
    with pytest.raises(CommandError) as e:
        reg.execute("no.such")
    assert e.value.code == "unknown_command"


def test_context_predicates(reg):
    state = {"pdf": False}
    reg.set_context("tab.pdf", lambda: state["pdf"])
    add(reg, context=("tab.pdf",))
    assert not reg.is_available("doc.rotate")
    with pytest.raises(CommandError) as e:
        reg.execute("doc.rotate")
    assert e.value.code == "context_unavailable"
    state["pdf"] = True
    assert reg.is_available("doc.rotate")
    reg.execute("doc.rotate")


def test_missing_or_failing_context_predicate_means_unavailable(reg):
    add(reg, id="a.missing", context=("not.registered",))
    reg.set_context("boom", lambda: 1 / 0)
    add(reg, id="a.boom", context=("boom",))
    assert not reg.is_available("a.missing") and not reg.is_available("a.boom")


def test_permissions_for_agents(reg):
    add(reg, permissions={"write"})
    agent = Caller("agent", "test-agent", permissions={"read"})
    assert reg.is_available("doc.rotate", USER)
    assert not reg.is_available("doc.rotate", agent)
    with pytest.raises(CommandError) as e:
        reg.execute("doc.rotate", caller=agent)
    assert e.value.code == "permission_denied" and "write" in e.value.message
    assert reg.describe(agent) == []  # агент не видит недоступные команды
    writer = Caller("agent", "w", permissions={"read", "write"})
    reg.execute("doc.rotate", caller=writer)


def test_handler_errors_are_wrapped(reg):
    def boom(ctx, p):
        raise RuntimeError("ошибка движка")

    add(reg, handler=boom)
    with pytest.raises(CommandError) as e:
        reg.execute("doc.rotate")
    assert e.value.code == "failed" and "ошибка движка" in e.value.message
    assert isinstance(e.value.__cause__, RuntimeError)


def test_invalid_result(reg):
    add(reg, handler=lambda c, p: 42, result={"type": "string"})
    with pytest.raises(CommandError) as e:
        reg.execute("doc.rotate")
    assert e.value.code == "invalid_result"


def test_cancellation(reg):
    started, release = threading.Event(), threading.Event()

    def long(ctx, p):
        started.set()
        release.wait(5)
        ctx.token.raise_if_cancelled()
        return "done"

    add(reg, handler=long, cancellable=True)
    token = CancelToken()
    out = {}

    def run():
        try:
            out["r"] = reg.execute("doc.rotate", token=token)
        except CommandError as e:
            out["e"] = e.code

    t = threading.Thread(target=run)
    t.start()
    started.wait(5)
    token.cancel()
    release.set()
    t.join(5)
    assert out == {"e": "cancelled"}


def test_explicit_cancelled_exception(reg):
    def h(ctx, p):
        raise Cancelled()

    add(reg, handler=h)
    with pytest.raises(CommandError) as e:
        reg.execute("doc.rotate")
    assert e.value.code == "cancelled"


def test_journal_and_events_do_not_store_content(reg):
    events = []
    reg.bus.subscribe("command.*", events.append)
    reg.register(Command("doc.insert_text", "Вставить", lambda c, p: None,
                         params=object_schema({"text": {"type": "string"}, "password": {"type": "string"}})))
    reg.execute("doc.insert_text", {"text": "секретный текст", "password": "qwerty"}, caller=Caller("script", "s1"))
    with pytest.raises(CommandError):
        reg.execute("doc.insert_text", {"text": 1})
    j = list(reg.journal)
    assert [e.ok for e in j] == [True, False] and j[1].code == "invalid_params"
    assert j[0].params == {"text": "str", "password": "str"} and j[0].caller_kind == "script"
    dump = json.dumps([e.__dict__ for e in j], ensure_ascii=False) + json.dumps([e.data for e in events])
    assert "секретный" not in dump and "qwerty" not in dump
    assert [e.name for e in events] == ["command.executed", "command.failed"]


def test_services_available_to_handlers(reg):
    reg.services["main_window"] = "MW"
    add(reg, handler=lambda ctx, p: ctx.service("main_window"))
    assert reg.execute("doc.rotate") == "MW"
    add(reg, id="x.y", handler=lambda ctx, p: ctx.service("missing"))
    with pytest.raises(CommandError) as e:
        reg.execute("x.y")
    assert e.value.code == "failed"


def test_caller_validation():
    with pytest.raises(ValueError):
        Caller("robot")
    with pytest.raises(ValueError):
        Caller("agent", permissions={"sudo"})
