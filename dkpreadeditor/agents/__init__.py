# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""ИИ-агенты в DKP OS (Phase 2: 2E адаптер поставщиков, 2F Claude Code, 2G Codex).

Два способа работы, оба через официальные интерфейсы поставщиков:

* **Панель «Агент»** — задание, ответы и ход работы, подтверждение и отказ с различиями до
  применения, список изменённых файлов с отменой, остановка, продолжение разговора, модель, режим,
  стоимость и лимиты. Claude Code подключается через CLI ``claude -p`` (stream-json) и MCP-сервер
  подтверждений DKP OS (ADR-0015).
* **Полный интерфейс CLI во встроенном терминале** — «Claude Code в терминале», «Codex в терминале».

Ключи и учётные записи остаются у самих CLI: DKP OS их не читает и не хранит.
"""
from __future__ import annotations

import json
import os

import html

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import QMessageBox

from ..core.events import BUS
from ..core.processes import REGISTRY as PROCESSES
from ..core.schema import object_schema
from ..core.tasks import TASKS
from ..i18n import _t
from ..shell.commands_ui import ensure_command
from ..shell.host import adopt_pid
from ..utils import APP_NAME, settings
from .panel import AgentPanel
from .tools import LEVELS as TOOL_LEVELS
from .tools import level as tools_level
from .tools import sync_grants

STOP_GRACE_MS = 7000   # после вежливой остановки — завершение оставшихся деревьев процессов

__all__ = ["AgentStudio", "AgentPanel"]


class AgentStudio:
    def __init__(self, window):
        self.win = window
        self.panel = AgentPanel(self)
        window.addDockWidget(Qt.RightDockWidgetArea, self.panel)
        self.panel.hide()
        sync_grants()   # уровень доступа к инструментам DKP OS — гранты единой модели прав
        self.last_stop_report = None
        self._stop_targets = frozenset()

    # ------------------------------------------------------------------ папка
    def cwd(self):
        term = getattr(self.win, "terminal", None)
        if term is not None:
            return term.default_cwd()
        code = getattr(self.win, "code", None)
        root = getattr(code, "project_root", None)
        return root if root and os.path.isdir(root) else os.path.expanduser("~")

    def choose_folder(self):
        """«Папка…» — то же действие «Открыть папку проекта»: рабочая среда и новый разговор для другой
        папки (``AgentPanel.project_changed``)."""
        code = getattr(self.win, "code", None)
        if code is not None:
            code.open_folder()
        self.panel.refresh_state()

    # ------------------------------------------------------------------ действия
    def toggle(self, on=None):
        on = self.panel.isHidden() if on is None else on
        self.panel.setVisible(on)
        if on:
            self.panel.raise_()
            self.panel.refresh_state()
            self.panel.input.setFocus()
        return on

    def send(self, prompt):
        self.toggle(True)
        return self.panel.send(prompt)

    def claude_in_terminal(self, cont=False):
        argv = ["claude", "--continue"] if cont else ["claude"]
        return self._adopt_terminal(self.win.terminal.run_program(argv, cwd=self.cwd(), title="Claude Code"),
                                    "claude", "Claude Code")

    def codex_in_terminal(self):
        return self._adopt_terminal(self.win.terminal.run_program(["codex"], cwd=self.cwd(), title="Codex"),
                                    "codex", "Codex")

    def _adopt_terminal(self, view, agent, title):
        """Агент, запущенный командой DKP OS в терминале, — зарегистрированный ИИ-процесс (stop_all)."""
        proc = getattr(view, "proc", None)
        pid = getattr(proc, "pid", None)
        if view is None or not pid:
            return view
        entry = adopt_pid(pid, owner=f"agent:{agent}", title=f"{title} ({_t('терминал')})", ai=True,
                          stop=view.terminate, pgid=pid if os.name != "nt" else None)
        view.agent_entry = entry
        view.finished.connect(lambda _code, entry_id=entry.id: PROCESSES.forget(entry_id))
        return view

    # ------------------------------------------------------------------ общая остановка (A7)
    def stop_all(self, reason=""):
        """Остановить всю зарегистрированную ИИ-активность: ход агента в панели, вызовы инструментов
        DKP OS, фоновые задачи с признаком ИИ, процессы агентов (в том числе в терминале). Программы,
        запущенные пользователем вручную, не останавливаются, а перечисляются в отчёте."""
        reason = reason or _t("остановлено пользователем")
        report = {"panel": False, "tool_calls": 0, "tasks": 0, "processes": [], "not_managed": []}
        if self.panel.running:
            report["panel"] = bool(self.panel.stop())
        report["tool_calls"] = self.panel.tools.cancel_all(reason)
        report["tasks"] = len(TASKS.cancel_where(lambda st: st.ai))
        # Позднее принудительное завершение касается только остановленных сейчас процессов: ход,
        # начатый после остановки, не завершается (DKP-BUG-017). Таймер привязан к панели.
        targets = frozenset(e.id for e in PROCESSES.list(ai=True))
        self._stop_targets = targets
        report["processes"] = PROCESSES.stop_where(lambda e: e.id in targets, kill=False)
        QTimer.singleShot(STOP_GRACE_MS, self.panel, lambda ids=targets: self._stop_all_finish(ids))
        term = getattr(self.win, "terminal", None)
        if term is not None:
            report["not_managed"] = [v.label for v in term.sessions()
                                     if v.running and getattr(v, "agent_entry", None) is None]
        counts = {"panel": report["panel"], "tool_calls": report["tool_calls"], "tasks": report["tasks"],
                  "processes": len(report["processes"]), "not_managed": len(report["not_managed"])}
        audit = getattr(getattr(self.win, "core", None), "audit", None)
        if audit is not None:
            try:
                audit.record("user", "agent.stop_all", "agents", "done", **counts)
            except Exception:
                pass
        self.panel.journal.write("stop_all", actor="user", **counts)
        BUS.publish("agent.stop_all", counts, source="agents")
        msg = _t(f"Остановлено: ход агента — {'да' if report['panel'] else 'нет'}, вызовов инструментов — "
                 f"{report['tool_calls']}, задач — {report['tasks']}, процессов агентов — {len(report['processes'])}.")
        if report["not_managed"]:
            msg += " " + _t("Не остановлены (запущены не командами DKP OS): ") + ", ".join(report["not_managed"]) + "."
        self.panel.note(html.escape(msg), "#e0a000")
        status = getattr(self.win, "status", None)
        if status is not None:
            status.showMessage(msg, 10000)
        self.last_stop_report = report
        return report

    def _stop_all_finish(self, ids=None):
        """Через STOP_GRACE_MS: завершить деревья остановленных ИИ-процессов, которые ещё работают
        (без сирот). ``ids`` — записи реестра, остановленные вызовом ``stop_all`` (по умолчанию —
        последним); процессы, запущенные позже, не затрагиваются."""
        ids = self._stop_targets if ids is None else ids
        return PROCESSES.kill_where(lambda e: e.ai and e.id in ids)

    def show_journal(self):
        """Журнал действий агентов (все поставщики, независимо от панели)."""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtWidgets import QComboBox, QDialog, QHBoxLayout, QPlainTextEdit, QPushButton, QVBoxLayout
        journal = self.panel.journal
        dlg = QDialog(self.win)
        dlg.setWindowTitle(_t("Журнал действий агентов"))
        dlg.resize(1000, 600)
        lay = QVBoxLayout(dlg)
        row = QHBoxLayout()
        days = QComboBox()
        for name in journal.days():
            days.addItem(name[:-6], os.path.join(journal.dir, name))
        row.addWidget(days, 1)
        folder = QPushButton(_t("Открыть папку журнала"))
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(journal.dir)))
        row.addWidget(folder)
        lay.addLayout(row)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        lay.addWidget(view, 1)

        def fill():
            path = days.currentData()
            lines = []
            for r in journal.read(path) if path else []:
                extra = {k: v for k, v in r.items() if k not in ("ts", "kind")}
                lines.append(f"{r.get('ts', '')}  {r.get('kind', ''):16} {json.dumps(extra, ensure_ascii=False)[:600]}")
            view.setPlainText("\n".join(lines) or _t("Записей нет."))

        days.currentIndexChanged.connect(lambda _: fill())
        fill()
        dlg.show()
        self._journal_dlg = dlg
        return dlg

    def confirm_quit(self):
        if not self.panel.running:
            return True
        r = QMessageBox.question(self.win, APP_NAME, _t("Агент ещё работает. Остановить его и выйти?"))
        return r == QMessageBox.Yes

    def shutdown(self):
        self.panel.shutdown()

    # ------------------------------------------------------------------ меню и команды
    def build_menu(self, menubar):
        A = self.win._act
        self.act_panel = A(_t("Панель агента"), None, "Ctrl+Shift+A", cmd="agent.panel", perms={"ui"},
                           run=lambda mw, p: mw.agents.toggle())
        self.act_stop = A(_t("Остановить агента"), None, cmd="agent.stop", perms={"exec"},
                          run=lambda mw, p: mw.agents.panel.stop())
        self.act_stop_all = A(_t("Остановить всю ИИ-активность"), None, cmd="agent.stop_all", perms={"exec"},
                              run=lambda mw, p: mw.agents.stop_all() is not None)
        self.act_new = A(_t("Новый разговор с агентом"), None, cmd="agent.new_conversation", perms={"ui"},
                         run=lambda mw, p: mw.agents.panel.new_conversation())
        self.act_changes = A(_t("Изменения агента…"), None, cmd="agent.changes", perms={"ui", "read"},
                             run=lambda mw, p: mw.agents.panel.show_changes() is not None)
        self.act_journal = A(_t("Журнал действий агентов…"), None, cmd="agent.journal", perms={"ui", "read"},
                             run=lambda mw, p: mw.agents.show_journal() is not None)
        self.act_claude_term = A(_t("Claude Code в терминале"), None, cmd="agent.claude_terminal",
                                 perms={"exec", "net"}, run=lambda mw, p: mw.agents.claude_in_terminal() is not None)
        self.act_claude_cont = A(_t("Claude Code в терминале: продолжить последний разговор"), None,
                                 cmd="agent.claude_terminal_continue", perms={"exec", "net"},
                                 run=lambda mw, p: mw.agents.claude_in_terminal(True) is not None)
        self.act_codex_term = A(_t("Codex в терминале"), None, cmd="agent.codex_terminal", perms={"exec", "net"},
                                run=lambda mw, p: mw.agents.codex_in_terminal() is not None)
        self.act_connect_model = A(_t("Подключить модель…"), None, cmd="agent.connect_model", perms={"ui"},
                                   run=lambda mw, p: (mw.agents.toggle(True),
                                                      mw.agents.panel.connect_model())[1] is not None)
        ensure_command("agent.send", _t("Дать задание агенту"),
                       lambda mw, p: mw.agents.send(p["prompt"]), permissions={"exec", "net", "write"},
                       category=_t("Агенты"), description=_t("Отправляет задание ИИ-агенту в панели «Агент»"),
                       side_effects=_t("агент может читать и менять файлы проекта с подтверждения пользователя"),
                       result={"type": "boolean"},
                       params=object_schema({"prompt": {"type": "string", "minLength": 1}}, required=["prompt"]))
        m = menubar.addMenu(_t("&Агенты"))
        for a in (self.act_panel, self.act_new, self.act_changes, self.act_journal, self.act_stop,
                  self.act_stop_all, None, self.act_connect_model, None,
                  self.act_claude_term,
                  self.act_claude_cont, self.act_codex_term):
            m.addSeparator() if a is None else m.addAction(a)
        # инструменты DKP OS для агента (MCP, 2H): по умолчанию выключены
        sub = m.addMenu(_t("Инструменты DKP OS для агента"))
        group = QActionGroup(sub)
        self.act_tools = {}
        for lvl, title in (("off", _t("Выключены")),
                           ("read", _t("Только чтение (состояние Git, ошибки кода, отладка)")),
                           ("full", _t("Чтение и изменения (каждое изменение — с подтверждения)"))):
            a = A(title, None, cmd=f"agent.tools_{lvl}", perms={"ui"},
                  run=lambda mw, p, v=lvl: mw.agents.set_tools_level(v))
            a.setCheckable(True)
            group.addAction(a)
            sub.addAction(a)
            self.act_tools[lvl] = a
        self.act_tools[tools_level()].setChecked(True)
        return m

    def set_tools_level(self, lvl):
        """Уровень доступа агента к командам DKP OS; действует для новых заданий агента, а понижение —
        сразу (DKP OS проверяет уровень при каждом вызове)."""
        if lvl not in TOOL_LEVELS:
            return False
        settings().setValue("agents/dkp_tools", lvl)
        sync_grants(lvl)   # прежние гранты отзываются сразу
        self.panel.tools.revalidate(f"level={lvl}")   # выполняемые вызовы без прав — отменить (QA-002-001)
        self.act_tools[lvl].setChecked(True)
        self.panel.journal.write("tools_level", actor="user", level=lvl)
        self.panel.note(html.escape(_t("Инструменты DKP OS для агента: ") + self.act_tools[lvl].text() +
                                    _t(" (для следующего задания)")))
        return True
