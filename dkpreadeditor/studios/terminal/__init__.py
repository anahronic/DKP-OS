# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Встроенный терминал (Phase 2, 2C часть 1, DKP-DEV-002.03).

Нижняя панель «Терминал» с вкладками сеансов. Каждый сеанс — настоящий псевдотерминал
(ConPTY в Windows, PTY в Linux и macOS) с эмуляцией xterm: цвета, курсор, альтернативный экран,
изменение размера, Ctrl+C, вставка из буфера, история прокрутки, выделение мышью, ссылки на файлы
(Ctrl+щелчок по ``файл.py:12`` открывает файл в Code Studio).

Команды реестра: ``terminal.new``, ``terminal.toggle``, ``terminal.run`` (выполнить команду в новом
терминале), ``terminal.interrupt``, ``terminal.kill``, ``terminal.clear``.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDockWidget, QHBoxLayout, QMenu, QMessageBox, QTabWidget, QToolButton, QWidget

from ...core.schema import object_schema
from ...i18n import _t
from ...shell.commands_ui import ensure_command
from ...utils import APP_NAME, settings
from .pty import IS_WINDOWS, child_env, resolve
from .view import TerminalView

__all__ = ["Shell", "TerminalStudio", "TerminalView", "available_shells", "program_argv"]

# Windows PowerShell 5.1 и PSReadLine показывают ввод не-ASCII как «?», пока вывод консоли не в UTF-8
_PS_UTF8 = "[Console]::OutputEncoding=[Text.Encoding]::UTF8"


@dataclass(frozen=True)
class Shell:
    id: str
    name: str
    argv: tuple


def available_shells():
    """Оболочки, найденные в системе (первая — по умолчанию, если не выбрана другая)."""
    found = []
    if IS_WINDOWS:
        pwsh = resolve("pwsh.exe")
        if pwsh:
            found.append(Shell("pwsh", "PowerShell 7", (pwsh, "-NoLogo", "-NoExit", "-Command", _PS_UTF8)))
        ps = resolve("powershell.exe")
        if ps:
            found.append(Shell("powershell", "PowerShell", (ps, "-NoLogo", "-NoExit", "-Command", _PS_UTF8)))
        cmd = os.environ.get("COMSPEC") or resolve("cmd.exe")
        if cmd:
            found.append(Shell("cmd", _t("Командная строка (cmd)"), (cmd,)))
        for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramW6432", "")):
            bash = os.path.join(base, "Git", "bin", "bash.exe") if base else ""
            if bash and os.path.exists(bash):
                found.append(Shell("gitbash", "Git Bash", (bash, "--login", "-i")))
                break
        wsl = resolve("wsl.exe")
        if wsl:
            found.append(Shell("wsl", "WSL", (wsl,)))
    else:
        seen = set()
        for cand in (os.environ.get("SHELL"), "bash", "zsh", "fish", "sh"):
            path = resolve(cand) if cand else None
            if path and os.path.realpath(path) not in seen:
                seen.add(os.path.realpath(path))
                found.append(Shell(os.path.basename(path), os.path.basename(path), (path, "-i") if
                                   os.path.basename(path) in ("bash", "zsh", "sh") else (path,)))
    return found


def program_argv(argv):
    """Команда запуска программы. Пакетные файлы Windows (.cmd, .bat — например, обёртки npm)
    запускаются через cmd.exe /c."""
    argv = list(argv)
    exe = resolve(argv[0])
    if exe is None:
        raise FileNotFoundError(argv[0])
    if IS_WINDOWS and exe.lower().endswith((".cmd", ".bat")):
        return [os.environ.get("COMSPEC") or "cmd.exe", "/c", exe, *argv[1:]]
    return [exe, *argv[1:]]


class TerminalPanel(QDockWidget):
    def __init__(self, studio):
        super().__init__(_t("Терминал"), studio.win)
        self.studio = studio
        self.setObjectName("dock.terminal")
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self.close_index)
        self.tabs.currentChanged.connect(self._focus_current)
        corner = QWidget()
        lay = QHBoxLayout(corner)
        lay.setContentsMargins(0, 0, 4, 0)
        lay.setSpacing(2)
        self.new_btn = QToolButton()
        self.new_btn.setText("+")
        self.new_btn.setToolTip(_t("Новый терминал (выбор оболочки — стрелка)"))
        self.new_btn.setPopupMode(QToolButton.MenuButtonPopup)
        self.new_btn.clicked.connect(lambda: studio.new_terminal())
        self.shell_menu = QMenu(self.new_btn)
        self.shell_menu.aboutToShow.connect(self._fill_shells)
        self.new_btn.setMenu(self.shell_menu)
        lay.addWidget(self.new_btn)
        for text, tip, slot in (("⌃C", _t("Прервать (Ctrl+C)"), studio.interrupt),
                                ("■", _t("Завершить процесс"), studio.kill),
                                ("⌫", _t("Очистить"), studio.clear)):
            b = QToolButton()
            b.setText(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            lay.addWidget(b)
        self.tabs.setCornerWidget(corner, Qt.TopRightCorner)
        self.setWidget(self.tabs)

    def _fill_shells(self):
        self.shell_menu.clear()
        default = self.studio.default_shell()
        for sh in available_shells():
            a = self.shell_menu.addAction(sh.name, lambda s=sh.id: self.studio.new_terminal(s))
            a.setCheckable(True)
            a.setChecked(default is not None and sh.id == default.id)
        self.shell_menu.addSeparator()
        sub = self.shell_menu.addMenu(_t("Оболочка по умолчанию"))
        for sh in available_shells():
            a = sub.addAction(sh.name, lambda s=sh.id: settings().setValue("terminal/shell", s))
            a.setCheckable(True)
            a.setChecked(default is not None and sh.id == default.id)

    def _focus_current(self, _i):
        w = self.tabs.currentWidget()
        if w is not None and self.isVisible():
            w.setFocus()

    def showEvent(self, e):
        super().showEvent(e)
        if self.tabs.count() == 0:
            QTimer.singleShot(0, self, self._open_first)  # привязан к панели: не сработает после её удаления

    def _open_first(self):
        if self.tabs.count() == 0 and self.isVisible():
            self.studio.new_terminal()

    def views(self):
        return [self.tabs.widget(k) for k in range(self.tabs.count())]

    def close_index(self, idx, ask=True):
        view = self.tabs.widget(idx)
        if view is None:
            return True
        if ask and view.running and getattr(view, "important", False):
            r = QMessageBox.question(self, APP_NAME, _t(f"В терминале «{self.tabs.tabText(idx)}» выполняется "
                                                         "программа. Завершить её и закрыть терминал?"))
            if r != QMessageBox.Yes:
                return False
        view.close_session()
        self.tabs.removeTab(idx)
        view.deleteLater()
        if self.tabs.count() == 0:
            self.hide()
        return True


class TerminalStudio:
    def __init__(self, window):
        self.win = window
        self.panel = TerminalPanel(self)
        window.addDockWidget(Qt.BottomDockWidgetArea, self.panel)
        self.panel.hide()
        self._counter = {}

    # ------------------------------------------------------------------ оболочки и каталоги
    def default_shell(self):
        shells = available_shells()
        if not shells:
            return None
        want = settings().value("terminal/shell", "")
        for sh in shells:
            if sh.id == want:
                return sh
        return shells[0]

    def default_cwd(self):
        code = getattr(self.win, "code", None)
        root = getattr(code, "project_root", None)
        if root and os.path.isdir(root):
            return root
        tab = self.win.tabs.currentWidget() if hasattr(self.win, "tabs") else None
        path = getattr(tab, "path", None)
        if path and os.path.isdir(os.path.dirname(path)):
            return os.path.dirname(path)
        return os.path.expanduser("~")

    # ------------------------------------------------------------------ сеансы
    def sessions(self):
        return self.panel.views()

    def current(self):
        return self.panel.tabs.currentWidget()

    def _label(self, base):
        n = self._counter.get(base, 0) + 1
        self._counter[base] = n
        return base if n == 1 else f"{base} {n}"

    def _add(self, view, label, tooltip=""):
        view.label = label
        idx = self.panel.tabs.addTab(view, label)
        self.panel.tabs.setTabToolTip(idx, tooltip or label)
        self.panel.tabs.setCurrentIndex(idx)
        view.titleChanged.connect(lambda t, v=view: self._retitle(v, t))
        view.finished.connect(lambda code, v=view: self._on_finished(v, code))
        view.restartRequested.connect(lambda v=view: self._restart(v))
        view.openFileRequested.connect(self._open_file)
        self.panel.show()
        self.panel.raise_()
        view.setFocus()
        return view

    def _start(self, view, argv, cwd, env=None):
        try:
            view.start(argv, cwd=cwd, env=env)
        except OSError as e:
            view.feed(f"\x1b[31m{_t('Не удалось запустить')}: {' '.join(argv)}\r\n{e}\x1b[0m\r\n")
            return False
        return True

    def new_terminal(self, shell_id=None, cwd=None):
        shells = available_shells()
        shell = next((s for s in shells if s.id == shell_id), None) if shell_id else self.default_shell()
        if shell is None:
            QMessageBox.warning(self.win, APP_NAME, _t("Не найдена командная оболочка."))
            return None
        cwd = cwd if cwd and os.path.isdir(cwd) else self.default_cwd()
        view = TerminalView()
        view.important = False
        view.shell_id = shell.id
        self._add(view, self._label(shell.name), f"{shell.name} — {cwd}")
        self._start(view, list(shell.argv), cwd)
        return view

    def run_program(self, argv, cwd=None, title=None, env=None, important=True):
        """Запустить программу в новом терминале (например, Claude Code). ``important`` — спросить перед
        закрытием, пока программа работает."""
        cwd = cwd if cwd and os.path.isdir(cwd) else self.default_cwd()
        view = TerminalView()
        view.important = important
        view.shell_id = None
        self._add(view, self._label(title or os.path.basename(argv[0])), f"{' '.join(argv)} — {cwd}")
        try:
            real = program_argv(argv)
        except FileNotFoundError:
            view.feed(f"\x1b[31m{_t('Программа не найдена')}: {argv[0]}\x1b[0m\r\n")
            return view
        self._start(view, real, cwd, env=child_env(env))
        return view

    def run_in_shell(self, command, cwd=None, title=None):
        """Новый терминал с оболочкой по умолчанию, в которой выполняется ``command``. После команды
        оболочка остаётся открытой."""
        view = self.new_terminal(cwd=cwd)
        if view is None:
            return None
        if title:
            self._rename(view, self._label(title))
        view.send(command + "\r")
        return view

    def _rename(self, view, label):
        view.label = label
        idx = self.panel.tabs.indexOf(view)
        if idx >= 0:
            self.panel.tabs.setTabText(idx, label)

    def _retitle(self, view, title):
        idx = self.panel.tabs.indexOf(view)
        if idx >= 0 and title:
            self.panel.tabs.setTabToolTip(idx, title)

    def _on_finished(self, view, _code):
        idx = self.panel.tabs.indexOf(view)
        if idx >= 0:
            self.panel.tabs.setTabText(idx, f"{view.label} ({_t('завершён')})")

    def _restart(self, view):
        if view.restart() is not None:
            self._rename(view, view.label)

    def _open_file(self, path, line):
        tab = self.win.open_path(path) if getattr(self.win, "code", None) is None else self.win.code.open_file(path)
        if tab is not None and line and hasattr(tab, "editor") and hasattr(tab.editor, "go_to_line"):
            tab.editor.go_to_line(line)
        return tab

    # ------------------------------------------------------------------ действия
    def toggle(self, on=None):
        on = self.panel.isHidden() if on is None else on
        self.panel.setVisible(on)
        if on:
            self.panel.raise_()
            cur = self.current()
            if cur is not None:
                cur.setFocus()
        return on

    def interrupt(self):
        cur = self.current()
        return cur.interrupt() if cur is not None else False

    def kill(self):
        cur = self.current()
        if cur is not None and cur.running:
            cur.terminate()
            return True
        return False

    def clear(self):
        cur = self.current()
        if cur is not None:
            cur.clear()
        return cur is not None

    def confirm_quit(self):
        """Перед выходом: спросить, если в терминалах работают запущенные программы (агенты и т. п.)."""
        busy = [v for v in self.sessions() if v.running and getattr(v, "important", False)]
        if not busy:
            return True
        names = ", ".join(getattr(v, "label", "") for v in busy)
        r = QMessageBox.question(self.win, APP_NAME, _t(f"В терминале выполняются программы: {names}.\n"
                                                         "Завершить их и выйти?"))
        return r == QMessageBox.Yes

    def shutdown(self):
        for v in self.sessions():
            v.close_session()

    # ------------------------------------------------------------------ меню и команды
    def build_menu(self, menubar):
        A = self.win._act
        self.act_new = A(_t("Новый терминал"), None, "Ctrl+Shift+`", cmd="terminal.new", perms={"ui", "exec"},
                         run=lambda mw, p: mw.terminal.new_terminal() is not None)
        self.act_toggle = A(_t("Показать или скрыть терминал"), None, "Ctrl+`", cmd="terminal.toggle", perms={"ui"},
                            run=lambda mw, p: mw.terminal.toggle())
        self.act_interrupt = A(_t("Прервать (Ctrl+C)"), None, cmd="terminal.interrupt", perms={"exec"},
                               run=lambda mw, p: mw.terminal.interrupt())
        self.act_kill = A(_t("Завершить процесс терминала"), None, cmd="terminal.kill", perms={"exec"},
                          run=lambda mw, p: mw.terminal.kill())
        self.act_clear = A(_t("Очистить терминал"), None, cmd="terminal.clear", perms={"ui"},
                           run=lambda mw, p: mw.terminal.clear())
        ensure_command("terminal.run", _t("Выполнить команду в терминале"),
                       lambda mw, p: mw.terminal.run_in_shell(p["command"], p.get("cwd"), p.get("title")) is not None,
                       permissions={"exec"}, category=_t("Терминал"),
                       description=_t("Открывает новый терминал и выполняет в нём команду оболочки"),
                       side_effects=_t("запускает процессы"), result={"type": "boolean"},
                       params=object_schema({"command": {"type": "string", "minLength": 1},
                                             "cwd": {"type": "string"}, "title": {"type": "string"}},
                                            required=["command"]))
        m = menubar.addMenu(_t("&Терминал"))
        m.addAction(self.act_new)
        self.shells_menu = m.addMenu(_t("Новый терминал с оболочкой"))
        self.shells_menu.aboutToShow.connect(self._fill_shells_menu)
        m.addAction(self.act_toggle)
        m.addSeparator()
        for a in (self.act_interrupt, self.act_kill, self.act_clear):
            m.addAction(a)
        return m

    def _fill_shells_menu(self):
        self.shells_menu.clear()
        for sh in available_shells():
            self.shells_menu.addAction(sh.name, lambda s=sh.id: self.new_terminal(s))
