# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Один ход агента: процесс официального CLI (QProcess, без фоновых потоков) и разбор его вывода."""
from __future__ import annotations

import os
import signal
import subprocess
import sys

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from ..core import platform as P
from ..i18n import _t
from ..shell.host import adopt_qprocess, new_session
from ..studios.terminal.pty import child_env
from .events import ERROR, RESULT, AgentEvent

MAX_STDERR = 64 * 1024
STOP_TERM_MS, STOP_KILL_MS = 3000, 6000   # POSIX: SIGINT, затем SIGTERM, затем SIGKILL


class AgentRun(QObject):
    event = Signal(object)      # AgentEvent
    done = Signal(object)       # {"ok", "exit_code", "result", "stderr", "stopped"}

    def __init__(self, provider, exe, opts, approval=None, env=None, parent=None):
        super().__init__(parent)
        self.provider = provider
        self.exe = exe
        self.opts = opts
        self.approval = approval
        self.env = env if env is not None else child_env()
        self.proc = None
        self.result = None
        self.stopped = False
        self._buf = b""
        self._err = b""
        self._finished = False

    @property
    def running(self):
        try:
            return self.proc is not None and self.proc.state() != QProcess.NotRunning
        except RuntimeError:  # процесс уже удалён вместе с окном
            return False

    def start(self):
        argv, stdin_text = self.provider.command(self.exe, self.opts, self.approval)
        self.argv = argv
        p = QProcess(self)
        env = QProcessEnvironment()
        for k, v in self.env.items():
            env.insert(k, v)
        p.setProcessEnvironment(env)
        p.setProgram(argv[0])
        p.setArguments(argv[1:])
        p.setWorkingDirectory(self.opts.cwd)
        p.readyReadStandardOutput.connect(self._stdout)
        p.readyReadStandardError.connect(self._stderr)
        p.finished.connect(self._on_finished)
        p.errorOccurred.connect(self._on_error)
        self.session = new_session(p)   # POSIX: своя группа процессов — завершается целиком
        self.proc = p
        p.start()
        if not p.waitForStarted(15000):
            return False
        adopt_qprocess(p, owner=f"agent:{getattr(self.provider, 'ID', 'agent')}",
                       title=getattr(self.provider, "NAME", "agent"), ai=True, stop=self.stop, session=self.session)
        if stdin_text:
            p.write(stdin_text.encode("utf-8"))
        p.closeWriteChannel()
        return True

    def _emit_lines(self, final=False):
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            self._line(line)
        if final and self._buf.strip():
            self._line(self._buf)
            self._buf = b""

    def _line(self, raw):
        for ev in self.provider.parse(raw.decode("utf-8", errors="replace")):
            if ev.kind == RESULT:
                self.result = ev.data
            self.event.emit(ev)

    def _stdout(self):
        self._buf += bytes(self.proc.readAllStandardOutput())
        self._emit_lines()

    def _stderr(self):
        self._err = (self._err + bytes(self.proc.readAllStandardError()))[-MAX_STDERR:]

    def _on_error(self, err):
        if err == QProcess.FailedToStart:
            self.event.emit(AgentEvent(ERROR, _t("Не удалось запустить: ") + " ".join(self.argv[:1])))
            self._finish(-1)

    def _on_finished(self, code, _status):
        self._stdout()
        self._stderr()      # текст ошибки процесса мог не успеть прийти сигналом — не терять его
        self._emit_lines(final=True)
        self._finish(code)

    def _finish(self, code):
        if self._finished:
            return
        self._finished = True
        stderr = self._err.decode("utf-8", errors="replace").strip()
        ok = bool(self.result and self.result.get("ok")) and not self.stopped
        if not self.result and not self.stopped and stderr:
            self.event.emit(AgentEvent(ERROR, stderr[-2000:]))
        self.done.emit({"ok": ok, "exit_code": code, "result": self.result, "stderr": stderr,
                        "stopped": self.stopped})

    def stop(self):
        """Остановить ход. Разговор сохраняется в Claude Code, следующий ход его продолжит."""
        if not self.running:
            return False
        self.stopped = True
        pid = self.proc.processId()
        if sys.platform == "win32":
            # дерево процессов по PID: CLI, его команды и MCP-сервер подтверждений
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            try:
                os.kill(pid, signal.SIGINT)  # CLI завершает ход и записывает его
            except OSError:
                pass
            # таймеры привязаны к объекту хода: удалится он — Qt отменит и их
            QTimer.singleShot(STOP_TERM_MS, self, self._terminate_if_running)
            QTimer.singleShot(STOP_KILL_MS, self, self._kill_if_running)
        return True

    def _terminate_if_running(self):
        if self.running:
            self.proc.terminate()

    def _kill_if_running(self):
        if self.running:
            pid = self.proc.processId()
            if getattr(self, "session", False) and pid:
                P.kill_tree(pid, pgid=pid)   # вместе с потомками
            else:
                self.proc.kill()
