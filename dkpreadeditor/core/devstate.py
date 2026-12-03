# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Состояние разработки проекта для панели управления разработкой (2K).

Источники — файлы самого репозитория, без сети: ``PROJECT_STATE.json`` (задачи, подзадачи, статусы,
исполнители, зависимости, следующий шаг), ADR (``docs/architecture/adr/README.md``), передачи
(``docs/handoffs/``), записи проверки ``tools/verify.py`` (``.git/dkp-verify/<sha>.json``).
Запросы PR и CI (``gh``) выполняет оболочка отдельно, в фоне.

Модуль не импортирует Qt. Файлы проекта — недоверенные данные: размер ограничен, ошибки разбора не
роняют панель.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

MAX_STATE = 4 * 1024 * 1024
ACTIVE = {"PROPOSED", "APPROVED", "ASSIGNED", "IN_PROGRESS", "BLOCKED", "IMPLEMENTED", "UNDER_REVIEW",
          "CHANGES_REQUIRED"}
_ADR_ROW = re.compile(r"^\|\s*\[(\d{4})\]\(([^)]+)\)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*$")


def _read_json(path: Path, limit: int = MAX_STATE):
    try:
        if path.stat().st_size > limit:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load_state(root) -> dict | None:
    data = _read_json(Path(root) / "PROJECT_STATE.json")
    return data if isinstance(data, dict) else None


def tasks(state: dict) -> list[dict]:
    """[{id, title, status, assignee, priority, depends_on, active, subtasks: [...]}]."""
    out = []
    for t in (state or {}).get("tasks") or []:
        if not isinstance(t, dict):
            continue
        subs = [{"id": str(s.get("id", "")), "title": str(s.get("title", "")), "status": str(s.get("status", "")),
                 "note": str(s.get("note", ""))[:2000]}
                for s in t.get("subtasks") or [] if isinstance(s, dict)]
        status = str(t.get("status", ""))
        out.append({"id": str(t.get("id", "")), "title": str(t.get("title", "")), "status": status,
                    "assignee": str(t.get("assignee", "")), "priority": str(t.get("priority", "")),
                    "depends_on": [str(d) for d in t.get("depends_on") or []], "active": status in ACTIVE,
                    "description": str(t.get("description", ""))[:2000], "subtasks": subs})
    return out


def adrs(root) -> list[dict]:
    """ADR из таблицы ``docs/architecture/adr/README.md``: номер, файл, решение, автор, статус."""
    readme = Path(root) / "docs" / "architecture" / "adr" / "README.md"
    try:
        text = readme.read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        m = _ADR_ROW.match(line)
        if m:
            out.append({"number": m.group(1), "path": str(readme.parent / m.group(2)), "title": m.group(3),
                        "author": m.group(4), "status": m.group(5)})
    return out


def handoffs(root, state: dict | None = None) -> list[dict]:
    d = Path(root) / "docs" / "handoffs"
    known = {h.get("file"): h for h in (state or {}).get("handoffs") or [] if isinstance(h, dict)}
    out = []
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".md") and n != "TEMPLATE.md")
    except OSError:
        return out
    for n in names:
        rel = f"docs/handoffs/{n}"
        h = known.get(rel, {})
        out.append({"name": n[:-3], "path": str(d / n), "task": h.get("task", ""), "sha": h.get("sha", "")})
    return out


def git_dir(root) -> Path | None:
    p = Path(root) / ".git"
    if p.is_dir():
        return p
    if p.is_file():   # рабочая копия (worktree): «gitdir: <путь>»
        try:
            line = p.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if line.startswith("gitdir:"):
            g = Path(line[7:].strip())
            g = g if g.is_absolute() else (Path(root) / g)
            common = g / "commondir"
            if common.exists():
                try:
                    c = Path(common.read_text(encoding="utf-8").strip())
                    return c if c.is_absolute() else (g / c).resolve()
                except OSError:
                    return g
            return g
    return None


def verify_record(root, sha: str) -> dict | None:
    g = git_dir(root)
    if g is None or not re.fullmatch(r"[0-9a-f]{40}", sha or ""):
        return None
    rec = _read_json(g / "dkp-verify" / f"{sha}.json", 1024 * 1024)
    return rec if isinstance(rec, dict) else None


def summary(root, head: str = "") -> dict:
    """Сводка для панели и агента (MCP ``dev.project_state``)."""
    state = load_state(root)
    ts = tasks(state)
    active = [t for t in ts if t["active"]]
    rec = verify_record(root, head) if head else None
    return {"root": str(root), "has_state": state is not None,
            "project": (state or {}).get("project", ""), "phase": (state or {}).get("active_phase", ""),
            "next_action": (state or {}).get("next_action", ""),
            "tasks": [{"id": t["id"], "title": t["title"], "status": t["status"], "assignee": t["assignee"],
                       "subtasks": [{"id": s["id"], "status": s["status"], "title": s["title"]}
                                    for s in t["subtasks"]]} for t in active],
            "adrs": len(adrs(root)), "handoffs": len(handoffs(root, state)),
            "verify": None if rec is None else {"sha": rec.get("sha", ""), "scope": rec.get("scope", ""),
                                                "ok": rec.get("ok"), "clean": rec.get("clean"),
                                                "summary": rec.get("summary", {})}}
