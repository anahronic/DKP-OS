# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Аудит DKP-DEV-011-R1, замечание 10: отказ или сбой модуля не пропадает. Действие меню/клавиши сообщает об отказе
модуля (код ``context_unavailable`` с ``details.module_code``), молча пропускается только невыполненный контекст
DKP OS; журнал аудита помечает отказ, о котором сообщил сам модуль (его «permission_denied» не выдаётся за отказ
системы разрешений); упавший или зависший во время вызова плагин — сбой ``failed``, а не «контекст недоступен»."""
import importlib.util
import os

from PySide6.QtGui import QAction

from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.commands import Caller, Command, CommandError, CommandRegistry, REGISTRY
from dkpreadeditor.core.events import EventBus

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _register(cid, err=None, context=()):
    def handler(ctx, p):
        if err is not None:
            raise err
        return {}
    return REGISTRY.register(Command(cid, cid, handler, context=tuple(context)))


def test_a_bound_action_reports_a_refusal_of_a_module(qtbot):
    from dkpreadeditor.shell.commands_ui import bind
    seen = []
    ids = ("test.r1_10.module_refusal", "test.r1_10.module_permission", "test.r1_10.dkp_context")
    _register(ids[0], CommandError("context_unavailable", "the plugin crashed; restart it", ids[0],
                                   details={"module_code": "state"}))
    _register(ids[1], CommandError("permission_denied", "plugin folders are not granted", ids[1],
                                   details={"module_code": "permission_denied"}))
    REGISTRY.set_context("test.r1_10.never", lambda: False)
    _register(ids[2], context=("test.r1_10.never",))
    try:
        for cid in ids:
            a = QAction(cid)
            bind(a, cid, on_error=lambda e: seen.append((e.command_id, e.code)))
            a.trigger()
        qtbot.waitUntil(lambda: len(seen) >= 2, timeout=5000)
        qtbot.wait(200)
        assert seen == [(ids[0], "context_unavailable"), (ids[1], "permission_denied")]   # not the DKP context
    finally:
        for cid in ids:
            REGISTRY.unregister(cid)


def test_the_audit_marks_a_refusal_reported_by_the_module(tmp_path):
    reg = CommandRegistry(EventBus())
    reg.audit = AuditService(tmp_path / "audit", fsync=False)
    events = []
    reg.bus.subscribe("command.failed", lambda e: events.append(e.data))

    def module_refusal(ctx, p):
        raise CommandError("permission_denied", "refused by the module", "m.cmd", details={"module_code": "denied"})

    def dkp_refusal(ctx, p):
        raise CommandError("permission_denied", "refused by DKP OS", "d.cmd")
    reg.register(Command("m.cmd", "m", module_refusal))
    reg.register(Command("d.cmd", "d", dkp_refusal))
    agent = Caller("agent", "tester", frozenset({"read", "write"}))
    for cid in ("m.cmd", "d.cmd"):
        try:
            reg.execute(cid, {}, agent)
        except CommandError:
            pass
    failed = {r.resource: r for r in reg.audit.query() if r.decision == "failed"}
    assert failed["command:m.cmd"].metadata.get("origin") == "module"
    assert failed["command:m.cmd"].metadata.get("module_code") == "denied"
    assert "origin" not in failed["command:d.cmd"].metadata
    assert [e.get("origin") for e in events] == ["module", None]


def test_a_plugin_that_crashes_during_a_call_is_a_failure():
    spec = importlib.util.spec_from_file_location(
        "dkpas_worker_codes", os.path.join(ROOT, "modules", "dkp-as", "host_adapter", "worker.py"))
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    assert worker.ops_code("crashed") == "failed" and worker.ops_code("timeout") == "failed"
    assert worker.ops_code("changed") == "failed" and worker.ops_code("quarantined") == "failed"
    assert worker.ops_code("state") == "context_unavailable"            # "restart it": a refusal, shown to the user
    assert worker.ops_code("refused") == "context_unavailable"          # no editor on this platform
    assert worker.ops_code("permission_denied") == "permission_denied"
    assert worker.ops_code("invalid") == "invalid_params"
