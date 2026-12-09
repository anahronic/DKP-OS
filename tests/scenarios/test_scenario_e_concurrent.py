# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сценарий E (S-25 §10): «Все три подсистемы одновременно выполняют задачи. Общий Task Scheduler распределяет
ресурсы, Permission Manager контролирует полномочия, а Sandbox Manager обеспечивает необходимые границы
исполнения».

Одновременно: DKP-ACE генерирует ответ (ИИ-задача общего планировщика), DKP-CE проверяет вклад (задача общего
планировщика; недоверенный код вклада — в изолированной среде), DKP Court анализирует дело (команда — задача
общего планировщика; Court — отдельный процесс в изолированной среде). Полномочия у каждой подсистемы свои:
чужие операции и чужие данные закрыты. Остановка ИИ-активности затрагивает только ИИ-задачи. После завершения
планировщик пуст, в Sandbox Manager — только процесс включённого Court, после отключения — ничего."""
import pytest

from dkpreadeditor.core import sandbox as S
from dkpreadeditor.core.commands import USER, Caller, CommandError

from scenario_helpers import enable_ace, enable_ce, require_isolated, slow_engine, user_repo, wait_until

# проверка вклада идёт несколько секунд: остальные подсистемы работают в это же время
SLOW_CHECK = "import time\nimport app\ntime.sleep(6)\nraise SystemExit(0 if app.VALUE == 2 else 1)\n"


def ready_contribution(ce, repo) -> str:
    from dkp_ce.application.ideas import IdeaDraft
    task = ce.catalog.create_task({
        "module": "demo", "base_commit": repo["base"], "title": "Значение по умолчанию",
        "objective": "VALUE в app.py равно 2", "risk_class": "low",
        "acceptance": [{"criterion_id": "c1", "description": "VALUE равно 2", "evidence_requirement": "проверка",
                        "verification_method": "sandbox_test", "mandatory": True,
                        "test_command": "python check_c1.py"}]})
    ce.catalog.publish_task(task.task_id)
    idea = IdeaDraft(title=task.title, problem=task.objective, expected_behavior="VALUE = 2")
    spec = dict(ce.ideas.propose_spec(idea), base_commit=task.base_commit, approved_by_human=True,
                task_id=task.task_id)
    cid = ce.ideas.create_contribution_from_idea(idea, spec, author_alias="volunteer").contribution_id
    ce.workspace.approve_spec(cid)
    ce.ctx.host_repos["default"] = repo["path"]
    ce.workspace.enter_sandbox(cid)
    return cid


def overlap(a, b) -> bool:
    return a.started < b.finished and b.started < a.finished


@pytest.mark.timeout(900)
def test_three_subsystems_run_together_under_one_scheduler_permissions_and_sandbox(dkp):
    require_isolated(dkp)
    reg, sched, sandbox = dkp.reg, dkp.sched, dkp.sandbox
    ace = enable_ace(dkp)
    started = []
    slow_engine(ace, started)
    ce = enable_ce(dkp)
    dkp.mm.enable("dkp-court", ["secret.read", "secret.write"])
    assert dkp.mm.activate("dkp-court")["state"] == "active"
    cid = ready_contribution(ce, user_repo(dkp.tmp, {"app.py": "VALUE = 2\n", "check_c1.py": SLOW_CHECK}))
    case_id = reg.execute("court.case_create", {"title": "Возврат залога",
                                                "description": "Арендодатель не вернул залог 5000 шекелей."},
                          caller=USER)["case_id"]

    # --- одновременная работа -------------------------------------------------------------------------
    ai = reg.execute("ace.task", {"prompt": "Краткая сводка правил песочницы"}, caller=USER)
    assert wait_until(lambda: started)
    box = {}
    ce_task = ce.ctx.background.submit(
        "tests", lambda token: box.setdefault("ce", ce.workspace.run_tests(cid, cancel_check=lambda: token.cancelled)))
    assert wait_until(lambda: any(s["owner"] == "plugin:dkp-ce" for s in sandbox.active()))
    court = []
    court_task = reg.submit("court.case_analyze", {"case_id": case_id}, caller=USER,
                            on_done=lambda ok, value: court.append((ok, value)))
    assert court_task

    # Sandbox Manager: недоверенный код вклада и процесс Court — каждый в своём изолированном сеансе
    sessions = sandbox.active()
    owners = {s["owner"]: s for s in sessions}
    assert {"plugin:dkp-ce", "plugin:dkp-court"} <= set(owners)
    assert owners["plugin:dkp-ce"]["id"] != owners["plugin:dkp-court"]["id"]
    assert all(s["level"] == S.ISOLATED for s in sessions)
    assert "plugin:dkp-ace" not in owners                      # встроенный движок ACE не исполняет чужой код

    # Task Scheduler: задачи трёх подсистем одновременно, у каждой свой владелец и признак ИИ
    assert wait_until(lambda: sched.drain() >= 0 and bool(court), timeout=120)
    assert court[0][0] is True and court[0][1]["case_id"] == case_id
    live = {t.task_id: t for t in sched.active()}
    assert ai["task_id"] in live and ce_task in live           # ACE и CE ещё работают, Court уже ответил
    assert live[ai["task_id"]].owner == "plugin:dkp-ace" and live[ai["task_id"]].ai
    assert live[ce_task].owner == "plugin:dkp-ce" and live[ce_task].kind == "ce.tests" and not live[ce_task].ai
    court_st = sched.status(court_task)
    assert court_st.kind == "command" and court_st.owner == "ui:user" and court_st.state == "done"

    # Permission Manager: у каждой подсистемы только свои полномочия
    assert dkp.pm.check("plugin:dkp-ace", "inference.generate", "inference:*").allowed
    assert not dkp.pm.check("plugin:dkp-ce", "inference.generate", "inference:*").allowed   # ИИ CE — через ACE
    assert not dkp.pm.check("plugin:dkp-court", "inference.generate", "inference:*").allowed
    for name in ("dkp-ce", "dkp-ace"):                         # дела Court другим подсистемам закрыты
        with pytest.raises(CommandError) as e:
            reg.execute("court.case_get", {"case_id": case_id},
                        caller=Caller("plugin", name, permissions=frozenset({"read", "write", "exec"})))
        assert e.value.code == "permission_denied"
    with pytest.raises(CommandError) as e:                     # сеть Court: адрес не одобрен пользователем
        reg.execute("court.legal_acquire", {"source_id": "knesset-register", "consent": True}, caller=USER)
    assert "не одобрен" in e.value.message

    # остановка ИИ-активности затрагивает только ИИ-задачи: проверка вклада CE продолжается
    assert sched.cancel_where(lambda st: st.ai) == [ai["task_id"]]
    assert sched.wait(ai["task_id"], timeout=30).state in ("cancelled", "done")
    assert sched.status(ce_task).state == "running"
    assert sched.wait(ce_task, timeout=120).state == "done"
    report = box["ce"]["report"]
    assert report["status"] == "completed" and report["verified_criteria"] == ["c1"]

    # --- согласованное итоговое состояние ---------------------------------------------------------------
    ace_st, ce_st = sched.status(ai["task_id"]), sched.status(ce_task)
    assert overlap(ace_st, ce_st) and overlap(ace_st, court_st) and overlap(ce_st, court_st)
    assert wait_until(lambda: reg.execute("ace.task_status", {"job_id": ai["job_id"]},
                                          caller=USER)["status"] == "cancelled")
    assert sched.active() == []
    assert [s["owner"] for s in sandbox.active()] == ["plugin:dkp-court"]
    assert {r["owner"] for r in sandbox.history()} >= {"plugin:dkp-ce"}
    dkp.mm.deactivate_all()
    assert sandbox.active() == []
