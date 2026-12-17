# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Привязка действий интерфейса к реестру команд (DKP-DEV-001.06, ADR-0003).

QAction не вызывает слот напрямую: ``bind(action, id)`` превращает его срабатывание в
``REGISTRY.execute(id, caller=UI)``. Тот же обработчик выполняется из палитры, скрипта или агента.

Обработчики команд получают текущее главное окно из ``ctx.service("main_window")``, а не захватывают
конкретный экземпляр окна. Поэтому команда регистрируется один раз на процесс.
"""
import logging
import re

from PySide6.QtGui import QAction

from ..core.commands import REGISTRY, Caller, Command, CommandError
from ..core.schema import object_schema

log = logging.getLogger("dkp.shell")
UI = Caller.trusted("ui", "menu")  # доверенный контекст оболочки (QA-001-002)
PROPERTY = "dkp_command"


def clean_title(text: str) -> str:
    """«&Открыть…» → «Открыть…»; эмодзи-префиксы оставляем — это часть названия."""
    return re.sub(r"&(?!&)", "", text or "").strip()


def action_for(window, cmd_id: str):
    for a in window.findChildren(QAction):
        if a.property(PROPERTY) == cmd_id:
            return a
    return None


def ensure_command(cmd_id: str, title: str, run, *, checkable=False, context=(), permissions=(), category="",
                   shortcut="", description="", side_effects="", undoable=False, params=None, result=None) -> Command:
    """Регистрирует команду, если её ещё нет. ``run(main_window, params)`` выполняет действие."""
    existing = REGISTRY.get(cmd_id)
    if existing is not None:
        return existing
    if checkable:
        params = object_schema({"on": {"type": "boolean"}})

        def handler(ctx, p):
            mw = ctx.service("main_window")
            act = action_for(mw, cmd_id)
            on = p["on"] if "on" in p else not (act is not None and act.isChecked())
            if act is not None and act.isChecked() != on:
                act.blockSignals(True)
                act.setChecked(on)
                act.blockSignals(False)
            return run(mw, {"on": on})
    else:
        params = params or object_schema()

        def handler(ctx, p):
            return run(ctx.service("main_window"), p)
    return REGISTRY.register(Command(cmd_id, clean_title(title), handler, description=description, params=params,
                                     result=result or {},
                                     context=context, permissions=frozenset(permissions), side_effects=side_effects,
                                     undoable=undoable, category=category or cmd_id.split(".")[0],
                                     shortcut=shortcut))


def bind(action: QAction, cmd_id: str, on_error=None):
    """Срабатывание действия → выполнение команды через реестр."""
    action.setProperty(PROPERTY, cmd_id)

    def done(ok, value):
        if ok or not isinstance(value, CommandError):
            return
        # контекст DKP OS не выполнен — действие просто недоступно; отказ модуля (плагин упал, нет окна, несохранённые
        # изменения) — сообщение пользователю, а не тишина (аудит DKP-DEV-011-R1, замечание 10)
        from_module = isinstance(value.details, dict) and "module_code" in value.details
        if value.code == "context_unavailable" and not from_module:
            return
        log.error("Команда %s: %s", cmd_id, value)
        if on_error is not None:
            on_error(value)

    def trigger(checked=False):
        params = {"on": bool(checked)} if action.isCheckable() else {}
        # submit: обычная команда выполняется сразу, длительная часть (Work) — в фоне, окно не ждёт
        REGISTRY.submit(cmd_id, params, caller=UI, on_done=done)

    action.triggered.connect(trigger)
    return action


def register_contexts(get_window):
    """Предикаты контекста, общие для команд оболочки."""
    from ..core.tabs import capabilities

    def mw():
        return get_window()

    REGISTRY.set_context("tab.any", lambda: mw() is not None and mw().tabs.currentWidget() is not None)
    REGISTRY.set_context("tab.pdf", lambda: mw() is not None and mw().cur is not None)
    REGISTRY.set_context("tab.document", lambda: mw() is not None and mw().ctab is not None)
    REGISTRY.set_context("tab.code", lambda: mw() is not None and getattr(mw().ctab, "tab_kind", "") == "code")
    REGISTRY.set_context("tab.paged", lambda: mw() is not None and getattr(mw().ctab, "ruler", None) is not None)
    REGISTRY.set_context("tab.replace", lambda: mw() is not None and "replace" in capabilities(mw().ctab))
