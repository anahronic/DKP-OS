# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель управления разработкой (2K): задачи и статусы по ``PROJECT_STATE.json``, ADR и передачи,
проверки (``verify.py``, тесты задачи, CI), PR, рабочие копии задач и активность агентов.

Файлы проекта читаются без сети; PR и CI запрашиваются через ``gh`` в фоне (общий планировщик задач),
если GitHub CLI установлен. Двойной щелчок по ADR или передаче открывает файл в Code Studio.
"""
from __future__ import annotations

import json
import shutil

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QCheckBox, QDockWidget, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
                               QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ...core import devstate
from ...core.events import BUS
from ...core.git import GitRepo, find_root
from ...core.processes import REGISTRY as PROCESSES
from ...core.tasks import TASKS, TaskSpec
from ...i18n import _t

STATUS_COLORS = {"ACCEPTED": "#43a047", "CLOSED": "#43a047", "IMPLEMENTED": "#1e88e5", "UNDER_REVIEW": "#8e24aa",
                 "IN_PROGRESS": "#fb8c00", "BLOCKED": "#e53935", "CHANGES_REQUIRED": "#e53935",
                 "APPROVED": "#00897b", "PROPOSED": "#757575", "REJECTED": "#9e9e9e", "SUPERSEDED": "#9e9e9e"}


class DevPanel(QDockWidget):
    def __init__(self, studio):
        super().__init__(_t("Разработка"), studio.win)
        self.studio = studio
        self.win = studio.win
        self.setObjectName("dock.devpanel")
        self.root = None
        self.github = {}
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(4, 4, 4, 4)
        row = QHBoxLayout()
        self.header = QLabel()
        self.header.setWordWrap(True)
        row.addWidget(self.header, 1)
        self.only_active = QCheckBox(_t("Только активные"))
        self.only_active.setChecked(True)
        self.only_active.toggled.connect(lambda _on: self.refresh())
        row.addWidget(self.only_active)
        self.refresh_btn = QPushButton(_t("Обновить"))
        self.refresh_btn.clicked.connect(self.refresh)
        row.addWidget(self.refresh_btn)
        self.gh_btn = QPushButton(_t("PR и CI"))
        self.gh_btn.setToolTip(_t("Запросить PR и проверки CI через GitHub CLI (gh)"))
        self.gh_btn.clicked.connect(self.fetch_github)
        row.addWidget(self.gh_btn)
        lay.addLayout(row)
        self.tabs = QTabWidget()
        self.tasks_tree = self._tree([_t("Задача"), _t("Статус"), _t("Название"), _t("Исполнитель")])
        self.docs_tree = self._tree([_t("Документ"), _t("Статус"), _t("Название")])
        self.docs_tree.itemDoubleClicked.connect(self._open_doc)
        self.checks = QPlainTextEdit()
        self.checks.setReadOnly(True)
        self.prs_tree = self._tree(["PR", _t("Состояние"), _t("Название"), _t("Ветка")])
        self.work_tree = self._tree([_t("Объект"), _t("Состояние"), _t("Описание")])
        for w, title in ((self.tasks_tree, _t("Задачи")), (self.docs_tree, _t("ADR и передачи")),
                         (self.checks, _t("Проверки")), (self.prs_tree, "PR"),
                         (self.work_tree, _t("Копии и агенты"))):
            self.tabs.addTab(w, title)
        lay.addWidget(self.tabs, 1)
        self.setWidget(body)
        self._sub = BUS.subscribe("dev.task.*", self._on_task_event)
        self.destroyed.connect(lambda *_a, sub=self._sub: sub.cancel())   # окно закрыто — без подписки

    @staticmethod
    def _tree(headers):
        t = QTreeWidget()
        t.setHeaderLabels(headers)
        t.setRootIsDecorated(True)
        t.setAlternatingRowColors(True)
        return t

    def _on_task_event(self, _ev):
        if self.isVisible():
            self.refresh()

    # ------------------------------------------------------------------ данные
    def project_root(self):
        code = getattr(self.win, "code", None)
        t = self.studio.task()
        base = (t.repo if t else None) or getattr(code, "project_root", None)
        return find_root(base) if base else None

    def refresh(self):
        self.root = self.project_root()
        for tree in (self.tasks_tree, self.docs_tree, self.work_tree):
            tree.clear()
        if not self.root:
            self.header.setText(_t("Откройте папку репозитория (Код → Открыть папку проекта)."))
            self.checks.setPlainText("")
            self._fill_work()
            return False
        try:
            head = GitRepo(self.root).run("rev-parse", "HEAD", check=False).strip()
        except Exception:
            head = ""
        state = devstate.load_state(self.root)
        info = devstate.summary(self.root, head)
        if state is None:
            self.header.setText(_t(f"{self.root}: нет PROJECT_STATE.json"))
        else:
            self.header.setText(f"<b>{info['project'] or self.root}</b> · {info['phase']}<br>"
                                + _t("Дальше: ") + (info["next_action"] or "—"))
        self._fill_tasks(state)
        self._fill_docs(state)
        self._fill_checks(head, info)
        self._fill_work()
        self._fill_prs()
        return True

    def _status_item(self, item, col, status):
        item.setText(col, status)
        color = STATUS_COLORS.get(status)
        if color:
            item.setForeground(col, QBrush(QColor(color)))

    def _fill_tasks(self, state):
        only = self.only_active.isChecked()
        for t in devstate.tasks(state):
            if only and not t["active"]:
                continue
            it = QTreeWidgetItem([t["id"], "", t["title"], t["assignee"]])
            self._status_item(it, 1, t["status"])
            tip = t["description"]
            if t["depends_on"]:
                tip += "\n" + _t("Зависит от: ") + ", ".join(t["depends_on"])
            it.setToolTip(2, tip)
            for s in t["subtasks"]:
                if only and s["status"] in ("ACCEPTED", "CLOSED", "REJECTED", "SUPERSEDED"):
                    continue
                c = QTreeWidgetItem([s["id"], "", s["title"], ""])
                self._status_item(c, 1, s["status"])
                c.setToolTip(2, s["note"])
                it.addChild(c)
            self.tasks_tree.addTopLevelItem(it)
            it.setExpanded(t["active"])
        for k in range(4):
            self.tasks_tree.resizeColumnToContents(k)

    def _fill_docs(self, state):
        adr_group = QTreeWidgetItem([_t("Решения (ADR)"), "", ""])
        for a in devstate.adrs(self.root):
            it = QTreeWidgetItem([f"ADR-{a['number']}", a["status"], a["title"]])
            it.setData(0, Qt.UserRole, a["path"])
            adr_group.addChild(it)
        ho_group = QTreeWidgetItem([_t("Передачи (HANDOFF)"), "", ""])
        for h in devstate.handoffs(self.root, state):
            it = QTreeWidgetItem([h["name"], h["sha"][:10], h["task"]])
            it.setData(0, Qt.UserRole, h["path"])
            ho_group.addChild(it)
        for g in (adr_group, ho_group):
            self.docs_tree.addTopLevelItem(g)
            g.setExpanded(True)
        self.docs_tree.resizeColumnToContents(0)

    def _open_doc(self, item, _col):
        path = item.data(0, Qt.UserRole)
        if path:
            self.win.code.open_file(path)

    def _fill_checks(self, head, info):
        lines = [_t("Коммит: ") + (head[:12] or "—")]
        rec = info.get("verify")
        if rec:
            s = rec.get("summary") or {}
            lines.append(_t(f"Проверка verify.py ({rec.get('scope')}, рабочая копия "
                            f"{'чистая' if rec.get('clean') else 'с изменениями'}): ")
                         + ("ПРОЙДЕНА" if rec.get("ok") else "НЕ ПРОЙДЕНА")
                         + f" — {s.get('passed', 0)} passed, {s.get('failed', 0)} failed, {s.get('skipped', 0)} skipped")
        else:
            lines.append(_t("Проверка verify.py для этого коммита не запускалась (python tools/verify.py tests)."))
        t = self.studio.task()
        if t is not None and t.tests:
            lines.append(_t("Тесты задачи разработки: ") + (t.tests.get("summary") or str(t.tests.get("exit_code"))))
        runs = self.github.get("runs")
        if runs is not None:
            lines.append("")
            lines.append("CI (GitHub Actions):")
            for r in runs[:10]:
                lines.append(f"  {r.get('headSha', '')[:7]}  {r.get('status', '')}/{r.get('conclusion', '') or '…'}"
                             f"  {r.get('displayTitle', '')[:70]}")
        elif self.github.get("error"):
            lines.append("")
            lines.append(self.github["error"])
        self.checks.setPlainText("\n".join(lines))

    def _fill_prs(self):
        self.prs_tree.clear()
        for p in self.github.get("prs") or []:
            it = QTreeWidgetItem([f"#{p.get('number')}", p.get("state", ""), p.get("title", ""),
                                  p.get("headRefName", "")])
            it.setToolTip(2, p.get("url", ""))
            self.prs_tree.addTopLevelItem(it)

    def _fill_work(self):
        self.work_tree.clear()
        core = getattr(self.win, "core", None)
        ws_group = QTreeWidgetItem([_t("Рабочие области"), "", ""])
        if core is not None:
            for w in core.workspaces.list():
                ws_group.addChild(QTreeWidgetItem([w.kind, w.branch or "", f"{w.label or ''} {w.root}".strip()]))
        t = self.studio.task()
        task_group = QTreeWidgetItem([_t("Задача разработки"), _t("активна") if t else "—",
                                      f"{t.title} · {t.branch}" if t else ""])
        ai_group = QTreeWidgetItem([_t("Процессы ИИ"), "", ""])
        for e in PROCESSES.list(ai=True):
            ai_group.addChild(QTreeWidgetItem([e.owner, str(e.pid), e.title]))
        jobs = QTreeWidgetItem([_t("Фоновые задачи"), "", ""])
        for s in TASKS.active():
            jobs.addChild(QTreeWidgetItem([s.owner, s.state, s.title]))
        for g in (task_group, ws_group, ai_group, jobs):
            self.work_tree.addTopLevelItem(g)
            g.setExpanded(True)

    # ------------------------------------------------------------------ GitHub (в фоне)
    def fetch_github(self):
        if not self.root:
            return None
        gh = shutil.which("gh")
        if gh is None:
            self.github = {"error": _t("GitHub CLI (gh) не найден — PR и CI не показываются.")}
            self.refresh()
            return None
        root = self.root

        def work(ctx):
            out = {}
            r = ctx.run_process([gh, "pr", "list", "--state", "all", "--limit", "20", "--json",
                                 "number,title,state,headRefName,url"], cwd=root, timeout=60)
            out["prs"] = json.loads(r.stdout or b"[]") if r.returncode == 0 else []
            r2 = ctx.run_process([gh, "run", "list", "--limit", "10", "--json",
                                  "headSha,status,conclusion,displayTitle"], cwd=root, timeout=60)
            out["runs"] = json.loads(r2.stdout or b"[]") if r2.returncode == 0 else []
            if r.returncode != 0 and r2.returncode != 0:
                out["error"] = (r.stderr or r2.stderr).decode("utf-8", "replace").strip()[:500]
            return out

        def done(status, value):
            self.github = value if status.state == "done" and isinstance(value, dict) else \
                {"error": _t("GitHub: ") + (status.error or status.state)}
            self.refresh()
        return TASKS.submit(TaskSpec("devpanel.github", "user", "gh pr/run list"), work, on_done=done)
