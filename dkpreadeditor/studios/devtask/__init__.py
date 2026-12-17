# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Задача разработки — сценарий самостоятельной разработки DKP OS в самой DKP OS (2J).

1. Открыть репозиторий (папка проекта Code Studio) и начать задачу: DKP OS создаёт отдельную рабочую
   копию на новой ветке в управляемом каталоге и открывает её как папку проекта.
2. Агент получает начальное задание: прочитать AGENTS.md и PROJECT_STATE.json, найти файлы, предложить
   изменение; каждое изменение — с подтверждения пользователя, различия видны до применения.
3. Тесты задачи — в фоне (общий планировщик задач), результат — в панели агента и для агента.
4. Изменения — панель «Git» и «Изменения агента»; коммит — встроенный Git в копии задачи.
5. Завершить задачу (копия удаляется, ветка с коммитами остаётся) или отменить полностью (копия и
   ветка удаляются). Основная рабочая копия и работающая DKP OS не меняются ни в одном случае.
"""
from __future__ import annotations

import html
import json
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog, QMessageBox

from ...core.audit import utc_now
from ...core.commands import Work
from ...core import devstate
from ...core.devtask import (SANDBOX_LEVEL_SETTING, DevTask, agent_prompt, branch_name, find_python, parse_pytest,
                             sandbox_test_job)
from ...core import sandbox as S
from ...core.events import BUS, new_id
from ...core.git import GitRepo, find_root
from ...core.schema import object_schema
from ...core.tasks import Budget
from ...i18n import _t
from ...shell.commands_ui import ensure_command
from ...utils import APP_NAME, settings
from .panel import DevPanel

SETTING = "dev/task"
LIMITS_NOTE = _t("Задача разработки — для доверенного кода под вашим контролем. Агент работает с вашими правами; "
                 "тесты задачи выполняются в песочнице выбранного уровня (меню «Задача разработки» — «Уровень "
                 "песочницы тестов», по умолчанию — изолированная среда: без доступа к файлам пользователя, сети и "
                 "хранилищу секретов). Более слабые уровни — только для проверенного кода "
                 "(docs/SELF_DEVELOPMENT_THREATS.md).")
# S-26: экспериментальный код и тесты недоверенных проектов — только при нужной изоляции; по умолчанию — isolated
LEVEL_CHOICES = ((S.ISOLATED, "изолированная среда (по умолчанию): нет доступа к файлам пользователя, сети и хранилищу секретов"),
                 (S.RESTRICTED, "ограниченный процесс: файлы пользователя не изменить, но чтение и сеть открыты; только для проверенного кода"),
                 (S.TRUSTED, "доверенный процесс: без изоляции, только для своего кода"))
TEST_BUDGET = Budget(wall_seconds=1800, memory_mb=8192)


class DevTaskStudio:
    def __init__(self, window):
        self.win = window
        self.last_tests = None   # полный итог последнего прогона тестов (с хвостом вывода) — для диагностики
        self.panel = DevPanel(self)   # панель управления разработкой (2K)
        window.addDockWidget(Qt.RightDockWidgetArea, self.panel)
        self.panel.hide()

    # ------------------------------------------------------------------ состояние
    @property
    def workspaces(self):
        return self.win.core.workspaces

    def task(self) -> DevTask | None:
        raw = settings().value(SETTING, "")
        if not raw:
            return None
        try:
            t = DevTask.from_dict(json.loads(raw))
        except ValueError:
            t = None
        if t is None or not os.path.isdir(t.root):
            settings().remove(SETTING)
            return None
        try:
            self.workspaces.get(t.ws_id)
        except Exception:
            settings().remove(SETTING)
            return None
        return t

    def _save(self, t: DevTask | None):
        if t is None:
            settings().remove(SETTING)
        else:
            settings().setValue(SETTING, json.dumps(t.to_dict(), ensure_ascii=False))

    def _need(self) -> DevTask:
        t = self.task()
        if t is None:
            raise ValueError(_t("нет активной задачи разработки (Код → Задача разработки → Начать)"))
        return t

    def _record(self, operation, t: DevTask, **meta):
        try:
            self.win.core.audit.record("user", operation, f"workspace:{t.ws_id}", "done", branch=t.branch,
                                       repo=t.repo, **meta)
        except Exception:
            pass
        self.win.agents.panel.journal.write(operation.replace(".", "_"), actor="user", branch=t.branch,
                                            folder=t.root, **meta)
        BUS.publish(operation, {"workspace": t.ws_id, "branch": t.branch}, source="devtask")

    # ------------------------------------------------------------------ действия
    def start(self, title: str, base: str = "HEAD") -> dict:
        title = (title or "").strip()
        if not title:
            raise ValueError(_t("нужно название задачи"))
        if self.task() is not None:
            raise ValueError(_t("уже есть активная задача разработки: завершите или отмените её"))
        code = self.win.code
        repo = find_root(code.project_root or self.win.agents.cwd())
        if repo is None:
            raise ValueError(_t("папка проекта не в репозитории Git (Код → Открыть папку проекта)"))
        ws = self.workspaces.create_worktree(repo, branch_name(title, new_id()), base, owner="user", label=title)
        t = DevTask(ws.id, title, repo, ws.branch, ws.base_commit, ws.root, utc_now(),
                    return_root=code.project_root or "")
        self._save(t)
        code.open_folder(ws.root)
        panel = self.win.agents.panel
        if not panel.running:
            if panel.session_id:
                panel.new_conversation()   # разговор привязан к папке
            panel.input.setPlainText(agent_prompt(t))
        panel.refresh_state()
        self.win.agents.toggle(True)
        # S-24 §5: ограничение — в интерфейсе, а не только в документах
        panel.note(html.escape(LIMITS_NOTE), "#e0a000")
        self._record("dev.task.started", t, title=title)
        self.win.status.showMessage(_t(f"Задача разработки: ветка {t.branch}, папка {t.root}"), 10000)
        return t.to_dict()

    def status(self) -> dict:
        t = self.task()
        if t is None:
            return {"active": False}
        st = GitRepo(t.root, hooks=False).status()
        ahead = GitRepo(t.root, hooks=False).run("rev-list", "--count", f"{t.base_commit}..HEAD").strip()
        return {"active": True, "title": t.title, "branch": t.branch, "root": t.root, "repo": t.repo,
                "base_commit": t.base_commit, "commits": int(ahead or 0),
                "changed": sorted({e.path for e in st.entries}), "tests": t.tests}

    def sandbox_level(self) -> str:
        lv = settings().value(SANDBOX_LEVEL_SETTING, S.ISOLATED)
        return lv if lv in S.LEVELS else S.ISOLATED

    def choose_sandbox_level(self) -> bool:
        """Выбор уровня песочницы для тестов задачи. Уровень не понижается автоматически: если выбранного
        нет на компьютере, тесты не запускаются — пользователь может явно выбрать другой."""
        titles = [_t(t) for _lv, t in LEVEL_CHOICES]
        cur = [lv for lv, _t_ in LEVEL_CHOICES].index(self.sandbox_level())
        title, ok = QInputDialog.getItem(self.win, APP_NAME, _t("Уровень песочницы для тестов задачи:"), titles,
                                         cur, False)
        if not ok:
            return False
        lv = LEVEL_CHOICES[titles.index(title)][0]
        settings().setValue(SANDBOX_LEVEL_SETTING, lv)
        audit = getattr(getattr(self.win, "core", None), "audit", None)
        if audit is not None:
            try:
                audit.record("user", "dev.sandbox_level", "dev-task-tests", "done", level=lv)
            except Exception:
                pass
        return True

    def run_tests(self, paths=()) -> Work:
        """Тесты в копии задачи — в Sandbox Manager выбранного уровня (2N): копия задачи только на чтение,
        окружение с нуля, пределы ресурсов; нет уровня — отказ с причиной, без понижения. Длительная часть —
        в общем планировщике (окно не ждёт)."""
        t = self._need()
        level = self.sandbox_level()
        profile, argv = sandbox_test_job(t.root, find_python(t.repo), list(paths or ()), level=level)
        manager = self.win.core.sandbox

        def run(ctx):
            r = manager.run(profile, argv, owner="dev-task", title=t.title, token=ctx.token, ai=False)
            if r.status == "refused":
                res = parse_pytest("", -1)
                res.update(ok=False, summary=_t("тесты не запущены: ") + r.reason)
            else:
                res = parse_pytest(r.stdout + "\n" + r.stderr, -1 if r.exit_code is None else r.exit_code)
                if r.status not in ("finished", "failed"):
                    res.update(ok=False, summary=(res["summary"] + "; " if res["summary"] else "") + r.status
                               + (f" ({r.reason})" if r.reason else ""))
            res.update(sandbox_status=r.status, sandbox_level=r.level or level, sandbox_backend=r.backend,
                       sandbox_session=r.session)
            return res

        def then(res):
            self.last_tests = res
            cur = self.task()
            if cur is not None and cur.ws_id == t.ws_id:
                cur.tests = {k: res[k] for k in ("ok", "exit_code", "passed", "failed", "errors", "skipped", "summary")}
                cur.tests["at"] = utc_now()
                self._save(cur)
            msg = (_t("Тесты задачи: пройдены — ") if res["ok"] else _t("Тесты задачи: есть ошибки — ")) + \
                (res["summary"] or _t(f"код завершения {res['exit_code']}"))
            panel = self.win.agents.panel
            panel.note(html.escape(msg), "#43a047" if res["ok"] else "#e53935")
            if res["failed_tests"]:
                panel.note(html.escape(", ".join(res["failed_tests"][:10])), "#e53935")
            self.win.status.showMessage(msg, 15000)
            self._record("dev.task.tests", t, ok=res["ok"], passed=res["passed"], failed=res["failed"])
            return res
        return Work(run, then, title=_t("Тесты задачи разработки"), budget=TEST_BUDGET)

    def show_changes(self) -> bool:
        self._need()
        self.win.git.toggle(True)
        self.win.git.panel.refresh()
        return self.win.agents.panel.show_changes() is not None

    def _leave(self, t: DevTask):
        self._save(None)
        code = self.win.code
        if t.return_root and os.path.isdir(t.return_root):
            code.open_folder(t.return_root)
        else:
            code.close_folder()
        panel = self.win.agents.panel
        if not panel.running and panel.session_id:
            panel.new_conversation()

    def finish(self) -> dict:
        """Завершить: рабочая копия удаляется, ветка с коммитами остаётся в репозитории."""
        t = self._need()
        if self.win.agents.panel.running:
            raise ValueError(_t("агент ещё работает — остановите его"))
        changed = GitRepo(t.root, hooks=False).status().entries
        if changed:
            raise ValueError(_t("в копии задачи есть незафиксированные изменения: зафиксируйте их или "
                                "отмените задачу полностью"))
        self._close_tabs(t.root)
        self.workspaces.dispose(t.ws_id)
        self._record("dev.task.finished", t)
        self._leave(t)
        return {"branch": t.branch, "repo": t.repo}

    def cancel(self, confirm=True) -> bool:
        """Полный откат: удалить рабочую копию и ветку задачи. Основная копия не меняется."""
        t = self._need()
        if confirm and QMessageBox.question(
                self.win, APP_NAME, _t(f"Отменить задачу «{t.title}» полностью? Копия задачи и ветка {t.branch} "
                                       "со всеми её изменениями и коммитами будут удалены. Основная рабочая копия "
                                       "не изменится.")) != QMessageBox.Yes:
            return False
        if self.win.agents.panel.running:
            self.win.agents.panel.stop()
        self._close_tabs(t.root, discard=True)
        self.workspaces.dispose(t.ws_id)
        repo = GitRepo(t.repo)
        if t.branch in [b for b, _cur, _up in repo.branches()]:
            repo.run("branch", "-D", t.branch)
        self._record("dev.task.cancelled", t)
        self._leave(t)
        return True

    def _close_tabs(self, root, discard=False):
        """Закрыть вкладки файлов копии задачи (перед её удалением)."""
        prefix = os.path.normcase(os.path.abspath(root)) + os.sep
        tabs = self.win.tabs
        for k in reversed(range(tabs.count())):
            path = getattr(tabs.widget(k), "path", None)
            if path and os.path.normcase(os.path.abspath(path)).startswith(prefix):
                w = tabs.widget(k)
                if discard and hasattr(w, "editor") and hasattr(w.editor, "document"):
                    w.editor.document().setModified(False)
                self.win.close_tab(k)

    def toggle_panel(self, on=None):
        on = self.panel.isHidden() if on is None else on
        self.panel.setVisible(on)
        if on:
            self.panel.raise_()
            self.panel.refresh()
        return on

    def project_state(self) -> dict:
        """Сводка состояния разработки (задачи, следующий шаг, проверка) — для агента и сценариев."""
        root = self.panel.project_root()
        if not root:
            return {"root": "", "has_state": False}
        head = GitRepo(root).run("rev-parse", "HEAD", check=False).strip()
        return devstate.summary(root, head)

    # ------------------------------------------------------------------ меню и команды
    def _ui(self, fn, *a):
        """Действие меню: понятное сообщение вместо ошибки команды."""
        try:
            return fn(*a)
        except (ValueError, OSError) as e:
            QMessageBox.information(self.win, APP_NAME, str(e))
            return None
        except Exception as e:   # ошибка Git и служб — текстом, окно продолжает работать
            QMessageBox.information(self.win, APP_NAME, f"{type(e).__name__}: {e}")
            return None

    def start_ui(self):
        title, ok = QInputDialog.getText(self.win, APP_NAME, _t("Название задачи разработки:"))
        if not ok or not title.strip():
            return False
        return self._ui(self.start, title) is not None

    def build_menu(self, code_menu):
        A = self.win._act
        self.act_panel = A(_t("Панель разработки"), None, cmd="dev.panel", perms={"ui"},
                           run=lambda mw, p: mw.devtask.toggle_panel())
        self.act_start = A(_t("Начать задачу разработки…"), None, cmd="dev.start_task", perms={"ui", "write"},
                           run=lambda mw, p: mw.devtask.start_ui())
        self.act_tests = A(_t("Запустить тесты задачи"), None, cmd="dev.task_tests", perms={"ui", "exec"},
                           run=lambda mw, p: mw.devtask._ui(mw.devtask.run_tests))
        self.act_level = A(_t("Уровень песочницы тестов…"), None, cmd="dev.sandbox_level", perms={"ui"},
                           run=lambda mw, p: mw.devtask.choose_sandbox_level())
        self.act_changes = A(_t("Изменения задачи"), None, cmd="dev.task_changes", perms={"ui", "read"},
                             run=lambda mw, p: bool(mw.devtask._ui(mw.devtask.show_changes)))
        self.act_finish = A(_t("Завершить задачу (ветка остаётся)"), None, cmd="dev.finish_task",
                            perms={"ui", "write"}, run=lambda mw, p: mw.devtask._ui(mw.devtask.finish) is not None)
        self.act_cancel = A(_t("Отменить задачу полностью…"), None, cmd="dev.cancel_task",
                            perms={"ui", "write", "dangerous"}, run=lambda mw, p: bool(mw.devtask._ui(mw.devtask.cancel)))
        # для агентов (MCP) и сценариев
        ensure_command("dev.task_status", _t("Состояние задачи разработки"), lambda mw, p: mw.devtask.status(),
                       permissions={"read"}, category=_t("Разработка"), result={"type": "object"},
                       description=_t("Ветка, папка, изменённые файлы, коммиты и последний прогон тестов задачи"))
        ensure_command("dev.project_state", _t("Состояние разработки проекта"),
                       lambda mw, p: mw.devtask.project_state(), permissions={"read"}, category=_t("Разработка"),
                       result={"type": "object"},
                       description=_t("Задачи и статусы из PROJECT_STATE.json, следующий шаг, последняя проверка"))
        ensure_command("dev.run_tests", _t("Запустить тесты задачи разработки"),
                       lambda mw, p: mw.devtask.run_tests(p.get("paths") or ()), permissions={"exec"},
                       category=_t("Разработка"), result={"type": "object"},
                       side_effects=_t("выполняет тесты проекта (код рабочей копии задачи)"),
                       description=_t("pytest в рабочей копии задачи; итог: пройдено, провалено, список ошибок"),
                       params=object_schema({"paths": {"type": "array", "items": {"type": "string"}}}))
        sub = code_menu.addMenu(_t("Задача разработки"))
        for a in (self.act_panel, None, self.act_start, None, self.act_tests, self.act_level, self.act_changes, None,
                  self.act_finish, self.act_cancel):
            sub.addSeparator() if a is None else sub.addAction(a)
        return sub
