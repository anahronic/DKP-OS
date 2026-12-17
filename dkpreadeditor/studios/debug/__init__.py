# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Отладчик (Phase 2, 2D, DAP): отладка программ Python в Code Studio.

* Точки останова — щелчок по колонке номеров строк или F9; сдвигаются вместе с текстом при правке
  и сохраняются между запусками программы.
* F5 — начать отладку текущего файла Python (несохранённые правки сначала сохраняются) или
  продолжить; F10 — шаг с обходом, F11 — шаг с заходом (на время паузы F11 не переключает
  полноэкранный режим), Shift+F11 — шаг с выходом, Shift+F5 — остановить, Ctrl+Shift+F5 —
  перезапустить. Строка, на которой остановлена программа, подсвечивается и отмечена стрелкой.
* Панель «Отладка» (Ctrl+Shift+D): стек вызовов, переменные, вывод программы, вычисление выражений.
* Адаптер — debugpy отдельным процессом (``dap.py``): в процесс DKP OS он не импортируется.
* Команды ``debug.*`` — для меню, палитры, скриптов и агентов (MCP, с разрешениями).
"""
from __future__ import annotations

import json
import os

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QMessageBox

from ...core import components
from ...core.commands import REGISTRY
from ...core.schema import object_schema
from ...i18n import _t
from ...shell.commands_ui import ensure_command
from ...utils import APP_NAME, settings
from ..code.lsp import console_python, project_python, split_command
from .dap import ENDED, PAUSED, RUNNING, DapSession
from .panel import DebugPanel

__all__ = ["DebugStudio", "DapSession", "DebugPanel"]

REASONS = {"breakpoint": "точка останова", "step": "шаг", "exception": "исключение", "pause": "пауза",
           "entry": "начало программы", "goto": "переход", "function breakpoint": "точка останова функции"}


def _key(path):
    return os.path.normcase(os.path.abspath(path))


def adapter_argv(language_id="python"):
    """Командная строка адаптера отладки или None. Python — debugpy из окружения DKP OS (поиск
    модуля без импорта); другой адаптер — настройка ``debug/adapter/<язык>``."""
    custom = settings().value(f"debug/adapter/{language_id}", "")
    if custom:
        return split_command(custom)
    if language_id == "python":
        comp = components.get("debugpy")        # независимый заменяемый компонент (D-060)
        if comp.available():
            return [console_python(), "-m", comp.module]
    return None


class DebugStudio:
    def __init__(self, window):
        self.win = window
        self.session = None
        self.frames = []
        self.frame_id = None
        self.location = None            # (путь, строка с 1) остановки
        self.stop_reason = ""
        self.variables = []             # переменные первой области выбранного кадра (для debug.state)
        self.last_program = None
        self.exit_code = None
        self._exec_tab = None
        self.breakpoints = {}           # ключ пути -> (путь, {строки с 1})
        self._load_breakpoints()
        self.panel = DebugPanel(self)
        window.addDockWidget(Qt.BottomDockWidgetArea, self.panel)
        term = getattr(getattr(window, "terminal", None), "panel", None)
        if term is not None:
            window.tabifyDockWidget(term, self.panel)
        self.panel.hide()
        # смена вкладки → update_actions вызывает MainWindow._tab_changed: связанный метод окна PySide
        # не вызывает, когда окно уже разрушается (lambda вызвалась бы и обратилась к удалённым вкладкам)

    # ------------------------------------------------------------------ состояние
    @property
    def state(self):
        return self.session.state if self.session is not None else ENDED

    @property
    def paused(self):
        return self.state == PAUSED

    def _code_tab(self):
        tab = self.win.ctab
        return tab if getattr(tab, "tab_kind", "") == "code" else None

    def update_actions(self):
        if not hasattr(self, "act_start"):
            return
        tab = self._code_tab()
        lang = getattr(getattr(tab, "language", None), "id", None)
        active = self.session is not None
        # F5 — только во вкладке кода: в редакторе LaTeX F5 — компиляция (иначе сочетание неоднозначно)
        self.act_start.setEnabled(tab is not None and ((not active and lang == "python") or self.paused))
        self.act_start.setText(_t("Продолжить") if self.paused else _t("Начать отладку"))
        for a in (self.act_over, self.act_into, self.act_out):
            a.setEnabled(self.paused)
        self.act_pause.setEnabled(self.state == RUNNING)
        self.act_stop.setEnabled(active)
        self.act_restart.setEnabled(active)
        self.act_toggle.setEnabled(tab is not None)

    def toggle_panel(self, on=None):
        on = self.panel.isHidden() if on is None else on
        self.panel.setVisible(on)
        if on:
            self.panel.raise_()
        return on

    # ------------------------------------------------------------------ точки останова
    def _load_breakpoints(self):
        try:
            data = json.loads(settings().value("debug/breakpoints", "{}") or "{}")
        except ValueError:
            data = {}
        for path, lines in data.items() if isinstance(data, dict) else ():
            ok = sorted({int(n) for n in lines if isinstance(n, int) and n >= 1})
            if ok:
                self.breakpoints[_key(path)] = (path, set(ok))

    def _save_breakpoints(self):
        data = {path: sorted(lines) for path, lines in self.breakpoints.values() if lines}
        settings().setValue("debug/breakpoints", json.dumps(data, ensure_ascii=False))

    def lines_for(self, path):
        entry = self.breakpoints.get(_key(path))
        return sorted(entry[1]) if entry else []

    def breakpoint_map(self):
        return {path: sorted(lines) for path, lines in self.breakpoints.values() if lines}

    def _store(self, path, lines):
        path = os.path.abspath(path)
        lines = {int(n) for n in lines if int(n) >= 1}
        if lines:
            self.breakpoints[_key(path)] = (path, lines)
        else:
            self.breakpoints.pop(_key(path), None)
        self._save_breakpoints()
        if self.session is not None:
            self.session.set_breakpoints(path, sorted(lines))

    def set_breakpoint(self, path, line, on=True):
        """Поставить или снять точку останова (строка с 1) — и в открытом файле, и в закрытом."""
        lines = set(self.lines_for(path))
        (lines.add if on else lines.discard)(int(line))
        self._store(path, lines)
        tab = self.win.code._open_tab_for(path, exact=True)
        if getattr(tab, "tab_kind", "") == "code":
            tab.editor.set_breakpoint_lines(lines)
        return sorted(lines)

    def toggle_breakpoint(self, tab=None, line=None):
        tab = tab or self._code_tab()
        if tab is None:
            return False
        if line is None:
            line = tab.editor.textCursor().blockNumber() + 1
        if not tab.path:
            self.win.status.showMessage(_t("Точки останова — в сохранённых файлах. Сначала сохраните файл."), 6000)
            return False
        lines = set(tab.editor.breakpoint_lines())
        on = line not in lines
        self.set_breakpoint(tab.path, line, on)
        return on

    def breakpoints_edited(self, tab):
        """Точки останова сдвинулись при правке текста."""
        if tab.path:
            self._store(tab.path, tab.editor.breakpoint_lines())

    def apply_to(self, tab):
        """Открыт файл кода: показать его точки останова (и строку остановки отладки)."""
        if not tab.path:
            return
        tab.editor.set_breakpoint_lines(self.lines_for(tab.path))
        if self.location and _key(self.location[0]) == _key(tab.path):
            tab.editor.set_exec_line(self.location[1] - 1)
            self._exec_tab = tab

    # ------------------------------------------------------------------ запуск и управление
    def start(self, path=None):
        """F5: начать отладку файла (по умолчанию — текущей вкладки) или продолжить с паузы."""
        if self.paused:
            return self.session.continue_()
        if self.session is not None:
            return False
        tab = None
        if path is None:
            tab = self._code_tab()
            if tab is None or not tab.path:
                QMessageBox.information(self.win, APP_NAME, _t("Откройте и сохраните файл Python, который нужно отладить."))
                return False
            if tab.modified and not tab.save():
                return False
            path = tab.path
        path = os.path.abspath(path)
        argv = adapter_argv("python")
        if argv is None:
            QMessageBox.warning(self.win, APP_NAME, _t("Отладчик Python (debugpy) не установлен."))
            return False
        root = self._root_for(path)
        launch = {"type": "python", "request": "launch", "name": "DKP OS", "program": path, "cwd": root,
                  "console": "internalConsole", "justMyCode": settings().value("debug/just_my_code", True, type=bool),
                  "python": [project_python(root) or console_python()], "subProcess": False,
                  "redirectOutput": True, "showReturnValue": True, "stopOnEntry": False,
                  "env": {"PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}}
        filters = ["uncaught"] + (["raised"] if settings().value("debug/break_on_raised", False, type=bool) else [])
        session = DapSession(argv, root, self.panel)
        session.state_changed.connect(self._on_state)
        session.stopped.connect(self._on_stopped)
        session.output.connect(lambda _cat, text: self.panel.write(text))
        session.ended.connect(lambda reason, s=session: self._on_ended(s, reason))
        self.session = session
        self.last_program = path
        self.exit_code = None
        self.panel.console.clear()
        self.panel.clear_pause()
        self.panel.write(_t(f"Отладка: {path}") + "\n")
        self.toggle_panel(True)
        if not session.start(launch, self.breakpoint_map(), filters):
            return False
        self.update_actions()
        return True

    def _root_for(self, path):
        root = getattr(self.win.code, "project_root", None)
        if root and _key(path).startswith(_key(root) + os.sep):
            return root
        return os.path.dirname(path)

    def continue_(self):
        return bool(self.session and self.session.continue_())

    def step_over(self):
        return bool(self.session and self.session.next())

    def step_into(self):
        return bool(self.session and self.session.step_in())

    def step_out(self):
        return bool(self.session and self.session.step_out())

    def pause(self):
        return bool(self.session and self.session.pause())

    def stop(self):
        if self.session is None:
            return False
        self.session.stop()
        return True

    def restart(self):
        program = self.last_program
        self.stop()
        return self.start(program) if program else False

    def shutdown(self):
        self.stop()

    # ------------------------------------------------------------------ события сеанса
    def _on_state(self, state):
        if state == RUNNING:
            self._clear_pause()
            self.panel.status.setText(_t("Программа выполняется. Shift+F5 — остановить."))
        self.update_actions()
        self.win._sync_toolbars()       # F11: шаг с заходом на время паузы

    def _clear_pause(self):
        self.frames, self.frame_id, self.location, self.variables = [], None, None, []
        self.panel.clear_pause()
        if self._exec_tab is not None:
            try:
                self._exec_tab.editor.set_exec_line(None)
            except RuntimeError:
                pass
            self._exec_tab = None

    def _on_stopped(self, body):
        self.stop_reason = body.get("reason", "")
        detail = body.get("text") or body.get("description") or ""
        gen = self.panel.generation + 1
        self.panel.clear_pause()            # generation → gen

        def got(frames):
            if gen != self.panel.generation or self.session is None:
                return
            self.frames = frames
            self.panel.show_stack(frames)
            reason = _t(REASONS.get(self.stop_reason, self.stop_reason))
            where = ""
            if frames:
                f = frames[0]
                where = f"{os.path.basename((f.get('source') or {}).get('path') or '?')}:{f.get('line', 0)}"
            self.panel.status.setText(_t(f"Пауза ({reason}): {where}") + (f" — {detail}" if detail else ""))
            if self.stop_reason == "exception" and detail:
                self.panel.write(_t(f"Исключение: {detail}") + "\n")
            if frames:
                self.select_frame(0)
        self.session.stack(got)

    def select_frame(self, index):
        if not 0 <= index < len(self.frames):
            return False
        f = self.frames[index]
        self.frame_id = f.get("id")
        path = (f.get("source") or {}).get("path")
        line = int(f.get("line") or 1)
        if self._exec_tab is not None:
            try:
                self._exec_tab.editor.set_exec_line(None)
            except RuntimeError:
                pass
            self._exec_tab = None
        self.location = None             # кадр без файла (встроенный код) — места в редакторе нет
        if path and os.path.isfile(path):
            self.location = (os.path.abspath(path), line)
            tab = self.win.code.open_file(path)
            if tab is not None:
                tab.editor.set_exec_line(line - 1)
                tab.editor.go_to_line(line)
                self._exec_tab = tab
        gen = self.panel.generation

        def got_scopes(scopes):
            now = self.panel.show_scopes(scopes, gen)
            if now is None or self.session is None:
                return
            if scopes and scopes[0].get("variablesReference"):
                self.session.variables(scopes[0]["variablesReference"],
                                       lambda vs: now == self.panel.generation and setattr(self, "variables", vs))
        if self.frame_id is not None:
            self.session.scopes(self.frame_id, got_scopes)
        return True

    def load_variables(self, ref, callback):
        if self.session is None or not ref:
            callback([])
            return
        self.session.variables(ref, callback)

    def evaluate(self, expression, callback):
        if not self.paused:
            callback(False, _t("программа не на паузе"))
            return
        self.session.evaluate(expression, self.frame_id, callback)

    def evaluate_sync(self, expression, timeout_ms=10000):
        """Вычислить выражение и дождаться ответа (команда для скриптов и агентов)."""
        if not self.paused:
            raise RuntimeError(_t("программа не на паузе"))
        loop, out = QEventLoop(), {}

        def done(ok, result):
            out["r"] = (ok, result)
            loop.quit()
        self.session.evaluate(expression, self.frame_id, done)
        QTimer.singleShot(timeout_ms, loop.quit)
        if "r" not in out:
            loop.exec()
        if "r" not in out:
            raise RuntimeError(_t("адаптер отладки не ответил"))
        ok, result = out["r"]
        if not ok:
            raise RuntimeError(result)
        return result

    def _on_ended(self, session, reason):
        if session is not self.session:
            return
        self.exit_code = session.exit_code
        self._clear_pause()
        self.session = None
        if reason:
            self.panel.write(_t(f"Отладка прервана: {reason}") + "\n")
        code = "" if self.exit_code is None else _t(f" (код завершения {self.exit_code})")
        self.panel.write(_t("Отладка завершена") + code + "\n")
        self.panel.status.setText(_t("Отладка завершена") + code)
        self.update_actions()
        self.win._sync_toolbars()
        session.deleteLater()

    def state_dict(self):
        return {"state": self.state, "reason": self.stop_reason if self.paused else "",
                "location": ({"path": self.location[0], "line": self.location[1]} if self.location else None),
                "stack": [{"name": f.get("name", ""), "path": (f.get("source") or {}).get("path", ""),
                           "line": f.get("line", 0)} for f in self.frames],
                "variables": [{"name": v.get("name", ""), "value": v.get("value", ""), "type": v.get("type", "")}
                              for v in self.variables],
                "exit_code": self.exit_code, "breakpoints": self.breakpoint_map()}

    # ------------------------------------------------------------------ меню и команды
    def build_menu(self, menubar):
        A = self.win._act
        C = ("tab.code",)
        self.act_start = A(_t("Начать отладку"), None, "F5", cmd="debug.start", perms={"ui", "exec"},
                           run=lambda mw, p: mw.debug.start())
        self.act_over = A(_t("Шаг с обходом"), None, "F10", cmd="debug.step_over", perms={"ui"},
                          run=lambda mw, p: mw.debug.step_over())
        self.act_into = A(_t("Шаг с заходом"), None, "F11", cmd="debug.step_into", perms={"ui"},
                          run=lambda mw, p: mw.debug.step_into())
        self.act_out = A(_t("Шаг с выходом"), None, "Shift+F11", cmd="debug.step_out", perms={"ui"},
                         run=lambda mw, p: mw.debug.step_out())
        self.act_pause = A(_t("Пауза"), None, cmd="debug.pause", perms={"ui"}, run=lambda mw, p: mw.debug.pause())
        self.act_stop = A(_t("Остановить отладку"), None, "Shift+F5", cmd="debug.stop", perms={"ui"},
                          run=lambda mw, p: mw.debug.stop())
        self.act_restart = A(_t("Перезапустить отладку"), None, "Ctrl+Shift+F5", cmd="debug.restart",
                             perms={"ui", "exec"}, run=lambda mw, p: mw.debug.restart())
        self.act_toggle = A(_t("Точка останова"), None, "F9", cmd="debug.toggle_breakpoint", context=C,
                            perms={"ui"}, run=lambda mw, p: mw.debug.toggle_breakpoint())
        self.act_panel = A(_t("Панель отладки"), None, "Ctrl+Shift+D", cmd="debug.panel", perms={"ui"},
                           run=lambda mw, p: mw.debug.toggle_panel())
        for a in (self.act_start, self.act_pause, self.act_over, self.act_into, self.act_out, self.act_restart,
                  self.act_stop):
            self.panel.toolbar.addAction(a)

        ensure_command("debug.run_file", _t("Отладить файл Python"),
                       lambda mw, p: mw.debug.start(p["path"]), permissions={"exec"}, category="Debug",
                       result={"type": "boolean"}, side_effects=_t("запускает программу под отладчиком"),
                       params=object_schema({"path": {"type": "string", "minLength": 1}}, required=["path"]))
        ensure_command("debug.set_breakpoint", _t("Поставить или снять точку останова"),
                       lambda mw, p: mw.debug.set_breakpoint(p["path"], p["line"], p.get("on", True)),
                       permissions={"ui"}, category="Debug", result={"type": "array"},
                       params=object_schema({"path": {"type": "string", "minLength": 1},
                                             "line": {"type": "integer", "minimum": 1},
                                             "on": {"type": "boolean"}}, required=["path", "line"]))
        ensure_command("debug.state", _t("Состояние отладки"), lambda mw, p: mw.debug.state_dict(),
                       permissions={"read"}, category="Debug", result={"type": "object"},
                       description=_t("Состояние, место остановки, стек вызовов, переменные, точки останова"))
        REGISTRY.set_context("debug.paused", lambda: bool(getattr(
            getattr(REGISTRY.services.get("main_window"), "debug", None), "paused", False)))
        ensure_command("debug.evaluate", _t("Вычислить выражение в отлаживаемой программе"),
                       lambda mw, p: mw.debug.evaluate_sync(p["expression"]), permissions={"exec", "dangerous"},
                       category="Debug", result={"type": "string"}, context=("debug.paused",),
                       side_effects=_t("выполняет произвольный код в отлаживаемой программе и может изменить её "
                                       "состояние"),
                       params=object_schema({"expression": {"type": "string", "minLength": 1}},
                                            required=["expression"]))
        m = menubar.addMenu(_t("&Отладка"))
        for a in (self.act_start, self.act_pause, self.act_over, self.act_into, self.act_out, None, self.act_restart,
                  self.act_stop, None, self.act_toggle, self.act_panel):
            m.addSeparator() if a is None else m.addAction(a)
        self.update_actions()
        return m
