# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.17 — изоляция обработчиков: сбой студии не роняет оболочку."""
import pytest

import samples as S
from dkpreadeditor.core.events import BUS, EventBus
from dkpreadeditor.core.formats import REGISTRY as FORMATS, FormatInfo
from dkpreadeditor.core.handlers import REGISTRY as HANDLERS, Handler, HandlerFailure, HandlerRegistry
from dkpreadeditor.texttab import TextDocTab


def boom(host, path, detection):
    raise RuntimeError("ошибка в сторонней студии")


def test_failing_handler_falls_back_to_next(main_window, tmp_path):
    HANDLERS.register(Handler("broken.text", "Сломанная студия", ("text",), boom, priority=100))
    events = []
    try:
        with BUS.subscribe("document.*", events.append):
            tab = main_window.open_path(S.make(tmp_path, ".txt"))
    finally:
        HANDLERS.unregister("broken.text")
    assert isinstance(tab, TextDocTab)                                   # открыл следующий обработчик
    names = [(e.name, e.data.get("handler")) for e in events]
    assert ("document.open_failed", "broken.text") in names
    assert ("document.opened", "document.edit") in names
    failed = next(e for e in events if e.name == "document.open_failed")
    assert failed.data["error"] == "RuntimeError" and "Съешь" not in str(failed.data)


@pytest.mark.allow_errors
def test_all_handlers_failing_shows_error_and_shell_survives(main_window, tmp_path, dialogs):
    fmt = FORMATS.register(FormatInfo("dkpbroken", "Сломанный формат", "document", (".dkpbroken",),
                                      caps={"detect": "tested"}))
    HANDLERS.register(Handler("broken.only", "Сломанная студия", ("dkpbroken",), boom))
    original_fallback = HANDLERS.fallback
    try:
        HANDLERS.fallback = lambda: None                                   # без резервного обработчика
        p = tmp_path / "x.dkpbroken"
        p.write_text("data", encoding="utf-8")
        assert main_window.open_path(str(p)) is None
    finally:
        HANDLERS.fallback = original_fallback
        HANDLERS.unregister("broken.only")
        FORMATS._formats.pop(fmt.id)
    assert any("ошибка в сторонней студии" in m for m in dialogs.kinds("critical"))
    assert main_window.open_path(S.make(tmp_path, ".pdf")) is not None  # оболочка продолжает работать


def test_none_result_stops_without_fallback(tmp_path):
    hr = HandlerRegistry(FORMATS, EventBus())
    calls = []
    hr.register(Handler("first", "f", ("text",), lambda h, p, d: calls.append("first"), priority=2))
    hr.register(Handler("second", "s", ("text",), lambda h, p, d: calls.append("second") or "tab", priority=1))
    assert hr.open(None, S.make(tmp_path, ".txt")) is None
    assert calls == ["first"]                                            # «обработано без вкладки»


def test_handler_failure_lists_all_attempts(tmp_path):
    hr = HandlerRegistry(FORMATS, EventBus())
    hr.register(Handler("a", "a", ("text",), boom, priority=2))
    hr.register(Handler("b", "b", ("text",), boom, priority=1))
    with pytest.raises(HandlerFailure) as e:
        hr.open(None, S.make(tmp_path, ".txt"))
    assert [h for h, _ in e.value.failures] == ["a", "b"]
