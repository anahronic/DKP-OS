# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сценарий A (S-25 §10): «Пользователь ставит задачу в DKP-OS, DKP-ACE выполняет разрешённые вычисления,
сохраняет результат и возвращает его пользователю».

Задача ставится командой DKP OS ``ace.task``; вычисление идёт задачей общего планировщика (владелец
``plugin:dkp-ace``, признак ИИ, бюджет по времени); результат хранится у ACE, переживает отключение и повторное
включение подсистемы и выдаётся только владельцу; без одобренного права вычисление не начинается."""
import pytest

from dkpreadeditor.core.commands import USER, Caller, CommandError

from scenario_helpers import enable_ace


def test_user_task_is_computed_stored_and_returned(dkp):
    enable_ace(dkp)
    r = dkp.reg.execute("ace.task", {"prompt": "Что делает сон?", "seed": 7, "max_tokens": 12}, caller=USER)
    assert r["status"] == "pending" and r["job_id"] and r["task_id"]
    st = dkp.sched.wait(r["task_id"], timeout=60)
    assert st.state == "done" and st.owner == "plugin:dkp-ace" and st.ai and st.kind == "ace.compute"
    res = dkp.reg.execute("ace.task_status", {"job_id": r["job_id"]}, caller=USER)
    assert res["status"] == "completed" and res["answer"].strip()
    prov = res["provenance"]
    assert prov["seed"] == 7 and prov["external"] is False and prov["source"] == "dkp-ace"
    assert prov["task_id"] == r["task_id"] and prov["model"]
    # разрешённое вычисление воспроизводимо: тот же запрос и seed — тот же ответ
    r2 = dkp.reg.execute("ace.task", {"prompt": "Что делает сон?", "seed": 7, "max_tokens": 12}, caller=USER)
    dkp.sched.wait(r2["task_id"], timeout=60)
    assert dkp.reg.execute("ace.task_status", {"job_id": r2["job_id"]}, caller=USER)["answer"] == res["answer"]
    # результат сохранён: переживает отключение и повторное включение DKP-ACE
    dkp.mm.deactivate("dkp-ace")
    assert dkp.mm.activate("dkp-ace")["state"] == "active"
    again = dkp.reg.execute("ace.task_status", {"job_id": r["job_id"]}, caller=USER)
    assert again["status"] == "completed" and again["answer"] == res["answer"]
    # чужая задача не выдаётся: другая подсистема не видит результат пользователя
    other = Caller("plugin", "dkp-ce", permissions=frozenset({"read", "exec"}))
    with pytest.raises(CommandError):
        dkp.reg.execute("ace.task_status", {"job_id": r["job_id"]}, caller=other)
    ops = {(rec.actor, rec.operation, rec.decision) for rec in dkp.audit.query()}
    assert ("plugin:dkp-ace", "jobs.submit", "allow") in ops


def test_task_without_permission_is_refused_before_any_work(dkp):
    enable_ace(dkp, ["command.read", "command.exec", "models.register", "settings.read"])
    before = len(dkp.sched.list())
    with pytest.raises(CommandError):
        dkp.reg.execute("ace.task", {"prompt": "Что делает сон?"}, caller=USER)
    assert len(dkp.sched.list()) == before                     # в планировщик ничего не попало


def test_interrupted_task_does_not_stay_running_after_restart(dkp):
    """Задача, которую прервало отключение подсистемы (или перезапуск DKP OS), получает итоговый статус."""
    from scenario_helpers import slow_engine, wait_until
    ace = enable_ace(dkp)
    started = []
    slow_engine(ace, started)
    r = dkp.reg.execute("ace.task", {"prompt": "долго"}, caller=USER)
    assert wait_until(lambda: started)
    dkp.mm.deactivate("dkp-ace")               # хост снимает задачи модуля
    st = dkp.sched.wait(r["task_id"], timeout=30)
    assert st.state in ("cancelled", "done")
    assert dkp.mm.activate("dkp-ace")["state"] == "active"
    res = dkp.reg.execute("ace.task_status", {"job_id": r["job_id"]}, caller=USER)
    assert res["status"] in ("cancelled", "failed") and res["answer"] is None
