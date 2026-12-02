# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Встроенный Git (Phase 2, 2C часть 2, DKP-DEV-002.03).

Панель «Git» (Ctrl+Shift+G): состояние рабочей копии, различия, подготовка и отмена изменений
(перед отменой — снимок папки), коммит (хуки выполняются), ветки, история, получение, забор и
отправка (отдельным процессом; в репозитории DKP OS отправку проверяет ``tools/verify.py``),
конфликты. Команды реестра ``git.*`` — для меню, палитры, скриптов и агентов (MCP, с разрешениями).
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt

from ...core.schema import object_schema
from ...i18n import _t
from ...shell.commands_ui import ensure_command
from .panel import GitPanel
from .repo import GitError, GitRepo, find_root

__all__ = ["GitStudio", "GitPanel", "GitRepo", "GitError", "find_root"]


class GitStudio:
    def __init__(self, window):
        self.win = window
        self.panel = GitPanel(self)
        window.addDockWidget(Qt.LeftDockWidgetArea, self.panel)
        files = getattr(getattr(window, "workspace", None), "files", None)
        if files is not None:
            window.tabifyDockWidget(files, self.panel)
        self.panel.hide()

    # ------------------------------------------------------------------ окружение
    def cwd(self):
        term = getattr(self.win, "terminal", None)
        return term.default_cwd() if term is not None else os.getcwd()

    def repo(self):
        self.panel.set_root_from_project(refresh=False)
        return self.panel.repo

    def open_file(self, path):
        code = getattr(self.win, "code", None)
        return code.open_file(path) if code is not None else self.win.open_path(path)

    def snapshot(self, root, label):
        agents = getattr(self.win, "agents", None)
        if agents is None:
            return None
        try:
            return agents.panel.snapshots.take(root, label=label)
        except OSError:
            return None

    def _journal(self, kind, **data):
        agents = getattr(self.win, "agents", None)
        if agents is not None:
            agents.panel.journal.write(kind, actor="user", **data)

    def journal_commit(self, root, sha, message):
        self._journal("git_commit", repo=root, commit=sha, message=message)

    def journal_network(self, root, op, code):
        self._journal("git_" + op, repo=root, exit_code=code)

    def toggle(self, on=None):
        on = self.panel.isHidden() if on is None else on
        self.panel.setVisible(on)
        if on:
            self.panel.raise_()
            self.panel.set_root_from_project()
        return on

    # ------------------------------------------------------------------ команды
    def _need_repo(self):
        repo = self.repo()
        if repo is None:
            raise GitError(("status",), -1, "", _t("папка проекта не в репозитории Git"))
        return repo

    def status_dict(self):
        st = self._need_repo().status()
        return {"branch": st.branch, "head": st.head, "upstream": st.upstream, "ahead": st.ahead,
                "behind": st.behind, "staged": [e.path for e in st.staged],
                "unstaged": [e.path for e in st.unstaged], "conflicts": [e.path for e in st.conflicts]}

    def build_menu(self, menubar):
        A = self.win._act
        self.act_panel = A(_t("Панель Git"), None, "Ctrl+Shift+G", cmd="git.panel", perms={"ui"},
                           run=lambda mw, p: mw.git.toggle())
        self.act_commit = A(_t("Зафиксировать изменения (коммит)"), None, cmd="git.commit_ui", perms={"ui", "write"},
                            run=lambda mw, p: (mw.git.toggle(True), mw.git.panel.commit())[1] is not None)
        self.act_branch = A(_t("Новая ветка…"), None, cmd="git.new_branch", perms={"ui", "write"},
                            run=lambda mw, p: (mw.git.toggle(True), mw.git.panel.new_branch())[1] is not None)
        self.act_history = A(_t("История Git…"), None, cmd="git.history", perms={"ui", "read"},
                             run=lambda mw, p: (mw.git.toggle(True), mw.git.panel.show_history())[1] is not None)
        acts_net = [A(title, None, cmd=f"git.{op}", perms=perms,
                      run=lambda mw, p, o=op: (mw.git.toggle(True), mw.git.panel.network(o))[1])
                    for title, op, perms in ((_t("Получить изменения (fetch)"), "fetch", {"net"}),
                                             (_t("Забрать изменения (pull)"), "pull", {"net", "write"}),
                                             (_t("Отправить коммиты (push)"), "push", {"ui", "net"}))]
        self.act_fetch, self.act_pull, self.act_push = acts_net

        # команды с параметрами — для скриптов, палитры и агентов (MCP)
        ensure_command("git.status", _t("Состояние репозитория Git"), lambda mw, p: mw.git.status_dict(),
                       permissions={"read"}, category="Git", result={"type": "object"},
                       description=_t("Ветка, подготовленные и изменённые файлы, конфликты"))
        ensure_command("git.diff", _t("Различия Git"),
                       lambda mw, p: (mw.git._need_repo().diff(p["path"], p.get("staged", False)) if p.get("path")
                                      else mw.git._need_repo().diff_all(p.get("staged", False))),
                       permissions={"read"}, category="Git", result={"type": "string"},
                       params=object_schema({"path": {"type": "string"}, "staged": {"type": "boolean"}}))
        ensure_command("git.log", _t("История коммитов Git"),
                       lambda mw, p: [c.__dict__ for c in mw.git._need_repo().log(p.get("n", 20))],
                       permissions={"read"}, category="Git", result={"type": "array"},
                       params=object_schema({"n": {"type": "integer", "minimum": 1, "maximum": 500}}))
        ensure_command("git.stage", _t("Подготовить файлы к коммиту"),
                       lambda mw, p: (mw.git._need_repo().stage(p["paths"]), mw.git.panel.refresh(), True)[2],
                       permissions={"write"}, category="Git", result={"type": "boolean"},
                       params=object_schema({"paths": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
                                            required=["paths"]))
        ensure_command("git.commit", _t("Зафиксировать изменения Git"),
                       lambda mw, p: mw.git._commit_cmd(p), permissions={"write"}, category="Git",
                       result={"type": "string"}, side_effects=_t("создаёт коммит в текущей ветке"),
                       params=object_schema({"message": {"type": "string", "minLength": 1},
                                             "all": {"type": "boolean"}}, required=["message"]))
        ensure_command("git.create_branch", _t("Создать ветку Git и перейти на неё"),
                       lambda mw, p: (mw.git._need_repo().create_branch(p["name"]), mw.git.panel.refresh(), p["name"])[2],
                       permissions={"write"}, category="Git", result={"type": "string"},
                       params=object_schema({"name": {"type": "string", "minLength": 1}}, required=["name"]))
        ensure_command("git.checkout", _t("Перейти на ветку Git"),
                       lambda mw, p: (mw.git._need_repo().checkout(p["branch"]), mw.git.panel.refresh(), True)[2],
                       permissions={"write"}, category="Git", result={"type": "boolean"},
                       params=object_schema({"branch": {"type": "string", "minLength": 1}}, required=["branch"]))

        m = menubar.addMenu(_t("&Git"))
        for a in (self.act_panel, None, self.act_commit, self.act_branch, self.act_history, None,
                  self.act_fetch, self.act_pull, self.act_push):
            m.addSeparator() if a is None else m.addAction(a)
        return m

    def _commit_cmd(self, p):
        repo = self._need_repo()
        sha = repo.commit(p["message"], all_changes=bool(p.get("all")))
        self.journal_commit(repo.root, sha, p["message"])
        self.panel.refresh()
        return sha
