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
from PySide6.QtWidgets import QMessageBox

from ...core.schema import object_schema
from ...i18n import _t
from ...shell.commands_ui import ensure_command
from ...utils import APP_NAME, settings
from .panel import GitPanel
from ...core.commands import CommandError, Work
from ...core.git import GitError, GitRepo, command_config, find_root, init_repository, task_runner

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

    # ------------------------------------------------------------------ доверие и создание репозитория
    @staticmethod
    def _key(root):
        return os.path.normcase(os.path.abspath(root))

    def untrusted_keys(self, root):
        """Ключи конфигурации репозитория, запускающие внешние программы, если пользователь не доверил
        репозиторий (пустой список — состояние можно читать)."""
        trusted = settings().value("git/trusted_repos", [], type=list) or []
        if self._key(root) in trusted:
            return []
        return command_config(root)

    def trust(self, root):
        keys = command_config(root)
        r = QMessageBox.question(
            self.win, APP_NAME,
            _t("В настройках репозитория заданы внешние программы, которые Git запускает при чтении состояния:") +
            "\n" + "\n".join(keys) + "\n\n" +
            _t(f"Доверять репозиторию «{root}» и показывать его состояние? Эти программы будут выполняться."))
        if r != QMessageBox.Yes:
            return False
        trusted = settings().value("git/trusted_repos", [], type=list) or []
        settings().setValue("git/trusted_repos", sorted(set(trusted) | {self._key(root)}))
        self._journal("git_trust", repo=root, keys=keys)
        self.panel.refresh()
        return True

    def init_repo(self):
        """Создать репозиторий в папке проекта — только после подтверждения пользователя."""
        folder = getattr(getattr(self.win, "code", None), "project_root", None)
        if not folder or not os.path.isdir(folder) or find_root(folder):
            return None
        if QMessageBox.question(self.win, APP_NAME, _t(f"Создать репозиторий Git в папке «{folder}»?\n"
                                                       "В ней появится служебная папка .git.")) != QMessageBox.Yes:
            return None
        try:
            root = init_repository(folder)
        except GitError as e:
            QMessageBox.warning(self.win, APP_NAME, _t("Не удалось создать репозиторий: ") + str(e))
            return None
        self._journal("git_init", repo=root)
        self.panel.set_root(root)
        return root

    # ------------------------------------------------------------------ команды
    def _need_repo(self):
        repo = self.repo()
        if repo is None:
            raise GitError(("status",), -1, "", _t("папка проекта не в репозитории Git"))
        keys = self.untrusted_keys(repo.root)
        if keys:
            raise CommandError("permission_denied", _t("репозиторий запускает внешние программы при чтении "
                                                       "состояния (") + ", ".join(keys) +
                               _t("); сначала доверьте его в панели Git"))
        return repo

    @staticmethod
    def _status_dict(st):
        return {"branch": st.branch, "head": st.head, "upstream": st.upstream, "ahead": st.ahead,
                "behind": st.behind, "staged": [e.path for e in st.staged],
                "unstaged": [e.path for e in st.unstaged], "conflicts": [e.path for e in st.conflicts]}

    def status_dict(self):
        return self._status_dict(self._need_repo().status())

    def _work(self, fn, then=None, refresh=False):
        """Команда Git с фоновой частью (S-22 §2): репозиторий определяется сейчас, в потоке интерфейса;
        ``git`` выполняется в общем планировщике задач (отмена и бюджет завершают процесс вместе с
        потомками); ``then`` и обновление панели — снова в потоке интерфейса."""
        root = self._need_repo().root

        def finish(value):
            if then is not None:
                value = then(root, value)
            if refresh:
                self.panel.refresh()
            return value
        return Work(lambda tctx: fn(GitRepo(root, runner=task_runner(tctx))), finish, title="git")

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
        self.act_init = A(_t("Создать репозиторий Git…"), None, cmd="git.init", perms={"ui", "write"},
                          run=lambda mw, p: mw.git.init_repo() is not None)

        # команды с параметрами — для скриптов, палитры и агентов (MCP)
        ensure_command("git.status", _t("Состояние репозитория Git"),
                       lambda mw, p: mw.git._work(lambda r: mw.git._status_dict(r.status())),
                       permissions={"read"}, category="Git", result={"type": "object"},
                       description=_t("Ветка, подготовленные и изменённые файлы, конфликты"))
        ensure_command("git.diff", _t("Различия Git"),
                       lambda mw, p: mw.git._work(lambda r: r.diff(p["path"], p.get("staged", False)) if p.get("path")
                                                  else r.diff_all(p.get("staged", False))),
                       permissions={"read"}, category="Git", result={"type": "string"},
                       params=object_schema({"path": {"type": "string"}, "staged": {"type": "boolean"}}))
        ensure_command("git.log", _t("История коммитов Git"),
                       lambda mw, p: mw.git._work(lambda r: [c.__dict__ for c in r.log(p.get("n", 20))]),
                       permissions={"read"}, category="Git", result={"type": "array"},
                       params=object_schema({"n": {"type": "integer", "minimum": 1, "maximum": 500}}))
        ensure_command("git.stage", _t("Подготовить файлы к коммиту"),
                       lambda mw, p: mw.git._work(lambda r: (r.stage(p["paths"]), True)[1], refresh=True),
                       permissions={"write"}, category="Git", result={"type": "boolean"},
                       params=object_schema({"paths": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
                                            required=["paths"]))
        ensure_command("git.commit", _t("Зафиксировать изменения Git"),
                       lambda mw, p: mw.git._commit_cmd(p), permissions={"write"}, category="Git",
                       result={"type": "string"}, side_effects=_t("создаёт коммит в текущей ветке"),
                       params=object_schema({"message": {"type": "string", "minLength": 1},
                                             "all": {"type": "boolean"}}, required=["message"]))
        ensure_command("git.create_branch", _t("Создать ветку Git и перейти на неё"),
                       lambda mw, p: mw.git._work(lambda r: (r.create_branch(p["name"]), p["name"])[1], refresh=True),
                       permissions={"write"}, category="Git", result={"type": "string"},
                       params=object_schema({"name": {"type": "string", "minLength": 1}}, required=["name"]))
        ensure_command("git.checkout", _t("Перейти на ветку Git"),
                       lambda mw, p: mw.git._work(lambda r: (r.checkout(p["branch"]), True)[1], refresh=True),
                       permissions={"write"}, category="Git", result={"type": "boolean"},
                       params=object_schema({"branch": {"type": "string", "minLength": 1}}, required=["branch"]))

        m = menubar.addMenu(_t("&Git"))
        for a in (self.act_panel, None, self.act_commit, self.act_branch, self.act_history, None,
                  self.act_fetch, self.act_pull, self.act_push, None, self.act_init):
            m.addSeparator() if a is None else m.addAction(a)
        return m

    def _commit_cmd(self, p):
        def then(root, sha):
            self.journal_commit(root, sha, p["message"])
            return sha
        return self._work(lambda r: r.commit(p["message"], all_changes=bool(p.get("all"))), then, refresh=True)
