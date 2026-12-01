# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Единый машиночитаемый реестр состояния проекта (PROJECT_STATE.json, схема 2) и сводки из него.

Governance §14 и MASTER_ROADMAP_GPT §7: человекочитаемое состояние не противоречит машиночитаемому.
PROJECT_STATE.md и docs/governance/TASK_REGISTRY.md генерируются из PROJECT_STATE.json и вручную не
редактируются. ``last_verified_sha`` — уже существующий проверенный коммит, а не тот, в котором
записывается сам файл. Только стандартная библиотека.

    python tools/project_state.py check                 проверить JSON и актуальность сводок
    python tools/project_state.py render                пересоздать PROJECT_STATE.md и TASK_REGISTRY.md
    python tools/project_state.py set-status ID STATUS  изменить статус задачи (и пересоздать сводки)
    python tools/project_state.py record-tests JUNIT.xml [--commit SHA] [--env TEXT]
                                                        записать результаты прогона тестов
"""
import argparse
import datetime
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "PROJECT_STATE.json"
OUT_STATE = ROOT / "PROJECT_STATE.md"
OUT_TASKS = ROOT / "docs" / "governance" / "TASK_REGISTRY.md"

SCHEMA_VERSION = 2
TOP_LEVEL = ["schema_version", "updated_at", "project", "project_version", "active_phase", "stable_tag",
             "baseline_sha", "last_verified_sha", "last_test_summary", "pending_adr", "next_action", "handoffs",
             "team", "blockers", "tasks"]
STATUSES = ["PROPOSED", "APPROVED", "ASSIGNED", "IN_PROGRESS", "BLOCKED", "IMPLEMENTED", "UNDER_REVIEW",
            "CHANGES_REQUIRED", "ACCEPTED", "CLOSED", "REJECTED", "SUPERSEDED"]
ACTIVE = {"PROPOSED", "APPROVED", "ASSIGNED", "IN_PROGRESS", "BLOCKED", "IMPLEMENTED", "UNDER_REVIEW",
          "CHANGES_REQUIRED"}
PRIORITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW"]
TASK_ID = re.compile(r"^DKP-(DEV|RD|ARCH|QA|SEC|LIC|INFRA|DOC|BUG|REL)-\d{3}$")
SUBTASK_ID = re.compile(r"^DKP-(DEV|RD|ARCH|QA|SEC|LIC|INFRA|DOC|BUG|REL)-\d{3}\.\d{2}$")
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
REQUIRED = ["id", "title", "assignee", "description", "priority", "depends_on", "acceptance", "components",
            "status", "commits", "tests", "verification", "limitations"]
HEADER = ("<!-- Сгенерировано из PROJECT_STATE.json командой `python tools/project_state.py render`. "
          "Не редактировать вручную. -->\n")


def load():
    return json.loads(STATE.read_text(encoding="utf-8"))


def save(data):
    STATE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def validate(data):
    errors = []
    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version должен быть {SCHEMA_VERSION}")
    for key in TOP_LEVEL:
        if key not in data:
            errors.append(f"нет поля верхнего уровня {key}")
    for key in ("baseline_sha", "last_verified_sha"):
        if key in data and not FULL_SHA.match(str(data[key])):
            errors.append(f"{key} должен быть полным SHA (40 hex)")
    assignees = {m["name"] for m in data.get("team", [])} | {"Founder"}
    ids = set()
    for t in data.get("tasks", []):
        tid = t.get("id", "?")
        for f in REQUIRED:
            if f not in t:
                errors.append(f"{tid}: нет поля {f}")
        if not TASK_ID.match(tid):
            errors.append(f"{tid}: неверный формат идентификатора")
        if tid in ids:
            errors.append(f"{tid}: дубликат")
        ids.add(tid)
        if t.get("status") not in STATUSES:
            errors.append(f"{tid}: недопустимый статус {t.get('status')}")
        if t.get("priority") not in PRIORITIES:
            errors.append(f"{tid}: недопустимый приоритет {t.get('priority')}")
        if t.get("assignee") not in assignees:
            errors.append(f"{tid}: исполнитель {t.get('assignee')} не в составе команды")
        for s in t.get("subtasks", []):
            if not SUBTASK_ID.match(s.get("id", "")) or not s["id"].startswith(tid + "."):
                errors.append(f"{tid}: неверный идентификатор подзадачи {s.get('id')}")
            if s.get("status") not in STATUSES:
                errors.append(f"{s.get('id')}: недопустимый статус {s.get('status')}")
    for t in data.get("tasks", []):
        for d in t.get("depends_on", []):
            if d not in ids:
                errors.append(f"{t['id']}: зависимость {d} не существует")
    for b in data.get("blockers", []):
        if b.get("task") and b["task"] not in ids:
            errors.append(f"{b['id']}: задача {b['task']} не существует")
    if data.get("active_phase", {}).get("task") not in ids:
        errors.append("active_phase.task не существует")
    return errors


def _cell(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def _list(items):
    return ", ".join(f"`{x}`" for x in items) if items else "—"


def _rel(path):
    try:
        return path.relative_to(ROOT)
    except ValueError:
        return path


def render_state(d):
    p, ph, st, tr = d["project"], d["active_phase"], d["stable_tag"], d["last_test_summary"]
    prev = d.get("previous_phase", {})
    tasks = d["tasks"]
    rm = d.get("roadmap", {})
    out = [HEADER, "# Состояние проекта DKP OS\n",
           f"**Обновлено:** {d['updated_at']} · **Версия:** {d['project_version']} · "
           f"**Стабильный тег:** `{st['tag']}` ({st['commit'][:7]}, {st['date']}) — {st['acceptance']}\n",
           f"**Текущий этап:** {ph['title']} — задача `{ph['task']}`, ветка `{ph['branch']}`.",
           (f"Предыдущий: `{prev.get('task')}` — **{prev.get('status')}** "
            f"(передача: [{prev.get('handoff')}]({prev.get('handoff')})).\n") if prev else "",
           f"**Следующее действие:** {d['next_action']}\n",
           f"**Baseline:** `{d['baseline_sha']}` · **Последний проверенный коммит:** `{d['last_verified_sha']}`\n",
           f"Миссия — [MANIFESTO.md](MANIFESTO.md). Долгосрочный план — [{Path(rm.get('baseline', 'docs/specifications/MASTER_ROADMAP_GPT.md')).name}]"
           f"({rm.get('baseline', 'docs/specifications/MASTER_ROADMAP_GPT.md')}) v{rm.get('baseline_version', '?')}; рабочая редакция — "
           f"[MASTER_ROADMAP.md](MASTER_ROADMAP.md) v{rm.get('working_version', '?')}. Все задачи — "
           "[docs/governance/TASK_REGISTRY.md](docs/governance/TASK_REGISTRY.md). Восстановление — "
           "[RECOVERY.md](RECOVERY.md). Источник данных — `PROJECT_STATE.json`.\n",
           "## Последний прогон тестов\n",
           f"* Локально ({tr['date']}, коммит `{tr['commit']}`, {tr['environment']}): всего **{tr['total']}**, "
           f"прошло **{tr['passed']}**, упало **{tr['failed']}**, xfail **{tr['xfailed']}**, пропущено **{tr['skipped']}**.",
           f"* CI: `{tr['ci']['conclusion']}` на `{tr['ci']['commit']}` ({tr['ci']['platform']}, {tr['ci']['scope']}).\n",
           "## Активные задачи\n",
           "| ID | Задача | Исполнитель | Приоритет | Статус |",
           "|----|--------|-------------|-----------|--------|"]
    for t in tasks:
        if t["status"] in ACTIVE:
            out.append(f"| `{t['id']}` | {_cell(t['title'])} | {t['assignee']} | {t['priority']} | **{t['status']}** |")
    cur = next((t for t in tasks if t["id"] == ph["task"]), None)
    if cur and cur.get("subtasks"):
        out += ["", f"### Подзадачи `{cur['id']}`\n", "| ID | Подзадача | Статус |", "|----|-----------|--------|"]
        out += [f"| `{s['id']}` | {_cell(s['title'])} | {s['status']} |" for s in cur["subtasks"]]
    out += ["", "## Блокирующие проблемы\n"]
    out += [f"* **{b['id']}** — {b['description']} (ждёт: {b['waiting_for']}; задача `{b['task']}`)"
            for b in d["blockers"]] or ["* нет"]
    out += ["", "## Непринятые ADR и открытые вопросы\n"]
    out += [f"* **{a}** — ожидает решения" for a in d["pending_adr"]]
    out += [f"* **{q['id']}** — {q['title']} → решает: {q['decides']} ([{q['file']}]({q['file']}))"
            for q in d.get("open_questions", [])]
    out += ["", "## Передачи результатов (handoff)\n"]
    out += [f"* `{h['task']}` — [{h['file']}]({h['file']}), проверенный коммит `{h['sha'][:10]}`; пакет: {h.get('package', '—')}"
            for h in d["handoffs"]] or ["* нет"]
    out += ["", "## Ожидаемые результаты исследований\n"]
    out += [f"* `{r['task']}` ({r['assignee']}): {r['deliverable']}. Приём: [{r['intake']}]({r['intake']})"
            for r in d.get("expected_research", [])] or ["* нет"]
    out += ["", "## Контрольные точки\n", "| ID | Контрольная точка | Критерий | Статус |",
            "|----|-------------------|----------|--------|"]
    out += [f"| {m['id']} | {_cell(m['title'])} | {_cell(m['criteria'])} | {m['status']} |" for m in d.get("milestones", [])]
    out += ["", "## Контуры\n", "| Контур | Где | Запуск |", "|--------|-----|--------|"]
    out += [f"| {c['name']} | {c['location']} | {c['launch']} |" for c in d.get("contours", [])]
    out += ["", "## Phase 2 и далее\n",
            "Не начинать без отдельного разрешения основателя, после DKP-QA-001 и DKP-ARCH-001 (ADR-0011).", ""]
    return "\n".join(x for x in out if x is not None)


def render_tasks(d):
    out = [HEADER, "# Реестр задач\n",
           "Правила (идентификаторы, статусы, уровни проверки): [DEVELOPMENT_RULES.md](DEVELOPMENT_RULES.md). "
           "IMPLEMENTED ≠ ACCEPTED: реализованная задача ещё не проверена независимо и не принята.\n",
           "| ID | Задача | Исполнитель | Приоритет | Статус | Зависит от |",
           "|----|--------|-------------|-----------|--------|------------|"]
    for t in d["tasks"]:
        out.append(f"| [`{t['id']}`](#{t['id'].lower()}) | {_cell(t['title'])} | {t['assignee']} | {t['priority']} | "
                   f"**{t['status']}** | {_list(t['depends_on'])} |")
    for t in d["tasks"]:
        out += ["", f"## {t['id']}", "", f"**{t['title']}**", "",
                f"* **Исполнитель:** {t['assignee']} · **Приоритет:** {t['priority']} · **Статус:** {t['status']}",
                f"* **Описание:** {t['description']}",
                f"* **Зависимости:** {_list(t['depends_on'])}",
                "* **Критерии приёмки:** " + ("; ".join(t["acceptance"]) if t["acceptance"] else "—"),
                f"* **Компоненты:** {_list(t['components'])}",
                f"* **Коммиты:** {_list(t['commits'])}",
                f"* **Тесты:** {_list(t['tests'])}",
                f"* **Результаты проверки:** {t['verification'] or '—'}",
                "* **Известные ограничения:** " + ("; ".join(t["limitations"]) if t["limitations"] else "—")]
        if t.get("subtasks"):
            out += ["", "| Подзадача | Название | Статус |", "|-----------|----------|--------|"]
            out += [f"| `{s['id']}` | {_cell(s['title'])} | {s['status']} |" for s in t["subtasks"]]
    out.append("")
    return "\n".join(out)


def outputs(d):
    return {OUT_STATE: render_state(d), OUT_TASKS: render_tasks(d)}


def cmd_check(_):
    d = load()
    errors = validate(d)
    for path, text in outputs(d).items():
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            errors.append(f"{_rel(path)} устарел — выполните: python tools/project_state.py render")
    for e in errors:
        print("ERROR:", e)
    if errors:
        raise SystemExit(1)
    print("PROJECT_STATE.json корректен; сводки актуальны.")


def cmd_render(_):
    d = load()
    errors = validate(d)
    if errors:
        raise SystemExit("\n".join("ERROR: " + e for e in errors))
    for path, text in outputs(d).items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        print("записано:", _rel(path))


def _find(d, tid):
    for t in d["tasks"]:
        if t["id"] == tid:
            return t
        for s in t.get("subtasks", []):
            if s["id"] == tid:
                return s
    raise SystemExit(f"задача {tid} не найдена")


def cmd_set_status(a):
    if a.status not in STATUSES:
        raise SystemExit(f"статус должен быть одним из: {', '.join(STATUSES)}")
    d = load()
    _find(d, a.id)["status"] = a.status
    d["updated_at"] = datetime.date.today().isoformat()
    save(d)
    cmd_render(a)


def cmd_record_tests(a):
    root = ET.parse(a.junit).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    total = sum(int(s.get("tests", 0)) for s in suites)
    failed = sum(int(s.get("failures", 0)) + int(s.get("errors", 0)) for s in suites)
    skipped_all = sum(int(s.get("skipped", 0)) for s in suites)
    xfailed = sum(1 for c in root.iter("testcase")
                  for sk in c.findall("skipped") if (sk.get("type") or "").endswith("xfail"))
    skipped = skipped_all - xfailed
    d = load()
    tr = d["last_test_summary"]
    tr.update(date=datetime.date.today().isoformat(), total=total, failed=failed, xfailed=xfailed, skipped=skipped,
              passed=total - failed - skipped_all)
    if a.commit:
        tr["commit"] = a.commit
    if a.env:
        tr["environment"] = a.env
    d["updated_at"] = tr["date"]
    save(d)
    cmd_render(a)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Реестр состояния проекта DKP OS")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check").set_defaults(fn=cmd_check)
    sub.add_parser("render").set_defaults(fn=cmd_render)
    s = sub.add_parser("set-status")
    s.add_argument("id")
    s.add_argument("status")
    s.set_defaults(fn=cmd_set_status)
    r = sub.add_parser("record-tests")
    r.add_argument("junit")
    r.add_argument("--commit")
    r.add_argument("--env")
    r.set_defaults(fn=cmd_record_tests)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
