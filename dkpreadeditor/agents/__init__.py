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

from PySide6.QtCore import Qt
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import QMessageBox

from ..core.schema import object_schema
from ..i18n import _t
from ..shell.commands_ui import ensure_command
from ..utils import APP_NAME, settings
from .panel import AgentPanel
from .tools import LEVELS as TOOL_LEVELS
from .tools import level as tools_level

__all__ = ["AgentStudio", "AgentPanel"]


class AgentStudio:
    def __init__(self, window):
        self.win = window
        self.panel = AgentPanel(self)
        window.addDockWidget(Qt.RightDockWidgetArea, self.panel)
        self.panel.hide()

    # ------------------------------------------------------------------ папка
    def cwd(self):
        term = getattr(self.win, "terminal", None)
        if term is not None:
            return term.default_cwd()
        code = getattr(self.win, "code", None)
        root = getattr(code, "project_root", None)
        return root if root and os.path.isdir(root) else os.path.expanduser("~")

    def choose_folder(self):
        code = getattr(self.win, "code", None)
        if code is not None and code.open_folder() is not None:
            if self.panel.session_id and not self.panel.running:
                self.panel.new_conversation()  # разговор привязан к папке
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
        return self.win.terminal.run_program(argv, cwd=self.cwd(), title="Claude Code")

    def codex_in_terminal(self):
        return self.win.terminal.run_program(["codex"], cwd=self.cwd(), title="Codex")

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
        ensure_command("agent.send", _t("Дать задание агенту"),
                       lambda mw, p: mw.agents.send(p["prompt"]), permissions={"exec", "net", "write"},
                       category=_t("Агенты"), description=_t("Отправляет задание ИИ-агенту в панели «Агент»"),
                       side_effects=_t("агент может читать и менять файлы проекта с подтверждения пользователя"),
                       result={"type": "boolean"},
                       params=object_schema({"prompt": {"type": "string", "minLength": 1}}, required=["prompt"]))
        m = menubar.addMenu(_t("&Агенты"))
        for a in (self.act_panel, self.act_new, self.act_changes, self.act_journal, self.act_stop, None,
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
        self.act_tools[lvl].setChecked(True)
        self.panel.journal.write("tools_level", actor="user", level=lvl)
        self.panel.note(html.escape(_t("Инструменты DKP OS для агента: ") + self.act_tools[lvl].text() +
                                    _t(" (для следующего задания)")))
        return True
