# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сценарий F (S-25 §10): «Пользователь отзывает разрешение, останавливает отдельную задачу или всю управляемую
ИИ-активность. Система корректно завершает процессы и сохраняет согласованное состояние».

Длительная ИИ-работа — задачи DKP-ACE в общем планировщике (движок генерирует до отмены). Проверяется: отмена
одной задачи не задевает другие; отзыв права останавливает уже идущую генерацию и закрывает новые задачи;
«Остановить всю ИИ-активность» главного окна DKP OS останавливает задачи ACE; ни одна запись не остаётся в
состоянии pending/running, планировщик и Sandbox Manager пусты."""
import pytest

from dkpreadeditor.core.commands import USER, CommandError

from scenario_helpers import ACE_TASK_PERMS, CORPUS, MODULES, enable_ace, slow_engine, wait_until


def jobs_in_flight(ace):
    return [j for j in ace.ctx.storage.jobs(limit=1000)
            if j is not None and j.status.value in ("pending", "running")]


def test_cancel_one_task_then_revoke_permission(dkp):
    ace = enable_ace(dkp)
    started = []
    slow_engine(ace, started)
    r1 = dkp.reg.execute("ace.task", {"prompt": "первая"}, caller=USER)
    r2 = dkp.reg.execute("ace.task", {"prompt": "вторая"}, caller=USER)
    assert wait_until(lambda: len(started) == 2)

    # отдельная задача: остановлена только она
    out = dkp.reg.execute("ace.task_cancel", {"job_id": r1["job_id"]}, caller=USER)
    assert dkp.sched.wait(r1["task_id"], timeout=30).state == "cancelled"
    assert wait_until(lambda: dkp.reg.execute("ace.task_status", {"job_id": r1["job_id"]},
                                              caller=USER)["status"] == "cancelled")
    assert out["job_id"] == r1["job_id"]
    assert dkp.sched.status(r2["task_id"]).state == "running"

    # отзыв права: идущая генерация останавливается, новые задачи не принимаются
    dkp.pm.revoke_where(lambda g: g.principal == "plugin:dkp-ace" and "inference.generate" in g.operations,
                        reason="scenario F", by="user")
    assert dkp.sched.wait(r2["task_id"], timeout=30).state in ("done", "cancelled")
    res2 = dkp.reg.execute("ace.task_status", {"job_id": r2["job_id"]}, caller=USER)
    assert res2["status"] == "cancelled" and "отозвано" in res2["message"] and res2["answer"] is None
    with pytest.raises(CommandError):
        dkp.reg.execute("ace.task", {"prompt": "третья"}, caller=USER)

    # согласованное состояние
    assert jobs_in_flight(ace) == []
    assert dkp.sched.active() == [] and dkp.sandbox.active() == []
    ops = {(r.actor, r.operation) for r in dkp.audit.query()}
    assert ("user", "permission.revoke") in ops


def test_stop_all_ai_activity_from_dkp_os_window(main_window, tmp_path, monkeypatch, dialogs):
    """Настоящая команда «Остановить всю ИИ-активность» (agent.stop_all) главного окна: задачи ACE в общем
    планировщике DKP OS (признак ИИ) отменяются, подсистема по событию останавливает свои движки."""
    from dkpreadeditor.core.commands import REGISTRY
    from dkpreadeditor.core.modules import ModuleManager
    from dkpreadeditor.core.tasks import TASKS
    from scenario_helpers import ace_of
    monkeypatch.setenv("DKP_ACE_PROFILE_DIR", str(tmp_path / "ace-standalone"))
    mm = ModuleManager(tmp_path / "mm", bundled_root=MODULES, services_factory=main_window._module_services,
                       audit=main_window.core.audit)
    monkeypatch.setattr(main_window, "modules", mm)
    mm.discover()
    try:
        mm.enable("dkp-ace", ACE_TASK_PERMS)
        assert mm.activate("dkp-ace")["state"] == "active"
        ace = ace_of(mm)
        ace.models.register_corpus(CORPUS)
        started = []
        slow_engine(ace, started)
        stopped = []
        original = ace.stop_all
        monkeypatch.setattr(ace, "stop_all", lambda reason="user": stopped.append(reason) or original(reason))
        runs = [REGISTRY.execute("ace.task", {"prompt": f"задача {i}"}, caller=USER) for i in range(2)]
        assert wait_until(lambda: len(started) == 2)
        assert all(TASKS.status(r["task_id"]).ai for r in runs)

        main_window.agents.stop_all()

        for r in runs:
            assert TASKS.wait(r["task_id"], timeout=30).state == "cancelled"
            assert REGISTRY.execute("ace.task_status", {"job_id": r["job_id"]}, caller=USER)["status"] == "cancelled"
        assert wait_until(lambda: stopped == ["agent.stop_all"])
        assert jobs_in_flight(ace) == []
        assert [t for t in TASKS.active() if t.owner == "plugin:dkp-ace"] == []
    finally:
        mm.deactivate_all()
