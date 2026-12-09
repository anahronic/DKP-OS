# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сценарий B (S-25 §10): «Пользователь добровольно выбирает задачу DKP-CE, создаёт изолированное рабочее
пространство, использует ИИ, проверяет результат и передаёт вклад на ревью».

DKP-CE и DKP-ACE включены в DKP OS. Рабочая копия вклада — git worktree в каталоге данных CE (репозиторий
пользователя не меняется); помощь ИИ — задача DKP-ACE в общем планировщике DKP OS (ответ — предложение, текст
запроса у ACE не хранится, ответ выдаётся один раз); проверка — утверждённая команда критерия в изолированной
среде DKP OS; критерий подтверждает только она, ответ ИИ — нет."""
from pathlib import Path

from scenario_helpers import ace_of, enable_ace, enable_ce, require_isolated, user_repo, wait_until

CHECK = "import app\nraise SystemExit(0 if app.VALUE == 2 else 1)\n"


def test_volunteer_contribution_with_ai_help_check_and_review(dkp):
    require_isolated(dkp)
    enable_ace(dkp)
    ce = enable_ce(dkp)
    from dkp_ce.application.ideas import IdeaDraft          # пакет модуля доступен после включения
    repo = user_repo(dkp.tmp, {"app.py": "VALUE = 1\n", "check_c1.py": CHECK})

    # задача сообщества в каталоге; пользователь сам выбирает её из списка
    task = ce.catalog.create_task({
        "module": "demo", "base_commit": repo["base"], "title": "Значение по умолчанию",
        "objective": "Изменить VALUE в app.py на 2", "risk_class": "low",
        "acceptance": [{"criterion_id": "c1", "description": "VALUE равно 2", "evidence_requirement": "проверка",
                        "verification_method": "sandbox_test", "mandatory": True,
                        "test_command": "python check_c1.py"}]})
    ce.catalog.publish_task(task.task_id)
    chosen = next(t for t in ce.catalog.list_tasks() if t.task_id == task.task_id)
    idea = IdeaDraft(title=chosen.title, problem=chosen.objective, expected_behavior="VALUE = 2")
    spec = dict(ce.ideas.propose_spec(idea), base_commit=chosen.base_commit, approved_by_human=True,
                task_id=chosen.task_id)
    contrib = ce.ideas.create_contribution_from_idea(idea, spec, author_alias="volunteer")
    cid = contrib.contribution_id
    ce.workspace.approve_spec(cid)

    # изолированное рабочее пространство: worktree в каталоге данных CE, репозиторий пользователя не меняется
    ce.ctx.host_repos["default"] = repo["path"]
    wt = Path(ce.workspace.enter_sandbox(cid)["worktree"]["path"]).resolve()
    assert Path(ce.ctx.profile_dir).resolve() in wt.parents          # каталог данных CE в DKP OS

    # ИИ через DKP OS: задача DKP-ACE в общем планировщике
    help_req = ce.help.request_help(cid, "c1", "explain")
    assert help_req["ace_available"] is True
    assert wait_until(lambda: ce.help.help_result(cid, help_req["job_id"])["done"], timeout=60)
    ace_tasks = [t for t in dkp.sched.list() if t.owner == "plugin:dkp-ace"]
    assert ace_tasks and all(t.ai for t in ace_tasks) and "plugin:dkp-ce" in ace_tasks[-1].title
    ace = ace_of(dkp.mm)
    job = ace.ctx.storage.job_get(help_req["job_id"])
    assert job.subject == "plugin:dkp-ce" and "prompt" not in job.payload      # текст запроса CE у ACE не хранится
    assert job.artifacts == []                                                  # ответ выдан один раз

    # до исправления проверка не проходит: ответ ИИ сам по себе критерий не подтверждает
    first = ce.workspace.run_tests(cid)
    assert first["report"]["status"] == "failed" and first["report"]["verified_criteria"] == []
    # пользователь вносит своё изменение и проверяет в изолированной среде DKP OS
    ce.workspace.write_file(cid, "app.py", "VALUE = 2\n")
    second = ce.workspace.run_tests(cid)
    assert second["report"]["status"] == "completed" and second["report"]["verified_criteria"] == ["c1"]
    assert second["contribution_state"] == "tested"
    runs = [r for r in dkp.sandbox.history() if r["owner"] == "plugin:dkp-ce"]
    assert runs and all(r["level"] == "isolated" for r in runs)
    assert (Path(repo["path"]) / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    # передача на ревью (с согласием на публикацию)
    consent = ce.settings.grant_consent("publish_contribution")
    c = ce.workspace.get_contribution(cid)
    c.consent_ref = consent.consent_id
    ce.ctx.storage.contributions.save_contribution(c, c.version)
    ce.review.submit_for_review(cid)
    assert ce.workspace.get_contribution(cid).state == "submitted"
