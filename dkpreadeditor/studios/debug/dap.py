# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Debug Adapter Protocol (2D): сеанс отладки с адаптером — отдельным процессом (stdio, кадры
``Content-Length``, как в LSP).

Порядок по протоколу: ``initialize`` → ``launch`` → событие ``initialized`` → точки останова
(``setBreakpoints`` по файлам, ``setExceptionBreakpoints``) → ``configurationDone``. Дальше
события ``stopped``/``continued``/``output``/``terminated``/``exited`` и запросы управления
(``continue``, ``next``, ``stepIn``, ``stepOut``, ``pause``) и просмотра (``stackTrace``, ``scopes``,
``variables``, ``evaluate``). Строки и колонки — с 1 (``linesStartAt1``).

Адаптер Python — debugpy (MIT; внутри — pydevd под EPL-1.0). EPL-1.0 несовместима с GPL при
связывании, поэтому debugpy **никогда не импортируется в процесс DKP OS**: адаптер запускается
командой ``python -m debugpy.adapter``, отлаживаемая программа — его процессом (проверяется тестом).
"""
from __future__ import annotations

import os

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal

from ...core.jsonframes import FrameReader, encode
from ...i18n import _t
from ...shell.host import adopt_qprocess

RUNNING, PAUSED, STARTING, ENDED = "running", "paused", "starting", "ended"


class DapSession(QObject):
    state_changed = Signal(str)
    stopped = Signal(dict)              # тело события stopped
    output = Signal(str, str)           # категория, текст
    ended = Signal(str)                 # причина ('' — программа завершилась штатно)

    def __init__(self, adapter_argv, cwd, parent=None):
        super().__init__(parent)
        self.argv = list(adapter_argv)
        self.cwd = cwd
        self.proc = None
        self.state = STARTING
        self.capabilities = {}
        self.thread_id = None
        self.exit_code = None
        self.stderr = b""
        self._seq = 0
        self._callbacks = {}
        self._frames = FrameReader()
        self._config = None              # (точки останова, фильтры исключений) до события initialized
        self._closing = False

    @property
    def running(self):
        try:
            return self.proc is not None and self.proc.state() != QProcess.NotRunning
        except RuntimeError:
            return False

    # ------------------------------------------------------------------ процесс и сообщения
    def start(self, launch_args, breakpoints, exception_filters=("uncaught",)):
        """Запустить адаптер и программу. ``breakpoints`` — {путь: [строки с 1]}."""
        p = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.remove("PYTHONPATH")
        p.setProcessEnvironment(env)
        p.setWorkingDirectory(self.cwd)
        p.readyReadStandardOutput.connect(lambda: self._feed(bytes(p.readAllStandardOutput())))
        p.readyReadStandardError.connect(lambda: self._err(bytes(p.readAllStandardError())))
        p.finished.connect(self._finished)
        self.proc = p
        p.start(self.argv[0], self.argv[1:])
        if not p.waitForStarted(15000):
            self._end(_t(f"не удалось запустить адаптер отладки: {self.argv[0]}"))
            return False
        adopt_qprocess(p, owner="service:debug", title="debug adapter", ai=False)
        self._config = (dict(breakpoints), list(exception_filters))
        self.request("initialize", {
            "clientID": "dkp-os", "clientName": "DKP OS", "adapterID": launch_args.get("type", "python"),
            "locale": "ru", "linesStartAt1": True, "columnsStartAt1": True, "pathFormat": "path",
            "supportsVariableType": True, "supportsRunInTerminalRequest": False,
            "supportsStartDebuggingRequest": False}, self._on_initialize)
        self.request("launch", launch_args, self._on_launch)
        return True

    def _err(self, data):
        self.stderr = (self.stderr + data)[-65536:]

    def _send(self, msg):
        if self.running:
            self.proc.write(encode(msg))

    def request(self, command, arguments=None, callback=None):
        self._seq += 1
        if callback is not None:
            self._callbacks[self._seq] = callback
        self._send({"seq": self._seq, "type": "request", "command": command, "arguments": arguments or {}})
        return self._seq

    def _feed(self, data):
        for msg in self._frames.feed(data):
            kind = msg.get("type")
            if kind == "response":
                cb = self._callbacks.pop(msg.get("request_seq"), None)
                if cb is not None:
                    cb(bool(msg.get("success")), msg.get("body") or {}, msg.get("message") or "")
            elif kind == "event":
                self._event(msg.get("event", ""), msg.get("body") or {})
            elif kind == "request":         # обратный запрос адаптера: не поддерживается
                self._seq += 1
                self._send({"seq": self._seq, "type": "response", "request_seq": msg.get("seq"),
                            "command": msg.get("command"), "success": False,
                            "message": "not supported by DKP OS"})

    def _on_initialize(self, ok, body, message):
        if not ok:
            self._end(message or "initialize")
            return
        self.capabilities = body

    def _on_launch(self, ok, _body, message):
        if not ok:
            self.output.emit("stderr", message + "\n")
            self.stop()

    def _event(self, name, body):
        if name == "initialized":
            bps, filters = self._config or ({}, [])
            for path, lines in bps.items():
                self.set_breakpoints(path, lines)
            self.request("setExceptionBreakpoints", {"filters": filters})
            self.request("configurationDone")
            self._set_state(RUNNING)
        elif name == "stopped":
            self.thread_id = body.get("threadId", self.thread_id)
            self._set_state(PAUSED)
            self.stopped.emit(body)
        elif name == "continued":
            self._set_state(RUNNING)
        elif name == "output":
            cat = body.get("category", "console")
            if cat != "telemetry":
                self.output.emit(cat, body.get("output", ""))
        elif name == "exited":
            self.exit_code = body.get("exitCode")
        elif name == "terminated":
            self.stop()

    def _set_state(self, state):
        if self.state != state and self.state != ENDED:
            self.state = state
            self.state_changed.emit(state)

    # ------------------------------------------------------------------ управление
    def set_breakpoints(self, path, lines):
        self.request("setBreakpoints", {"source": {"path": os.path.abspath(path), "name": os.path.basename(path)},
                                        "breakpoints": [{"line": int(n)} for n in sorted(set(lines))],
                                        "sourceModified": False})

    def _step(self, command):
        if self.state != PAUSED or self.thread_id is None:
            return False
        self._set_state(RUNNING)
        self.request(command, {"threadId": self.thread_id})
        return True

    def continue_(self):
        return self._step("continue")

    def next(self):
        return self._step("next")

    def step_in(self):
        return self._step("stepIn")

    def step_out(self):
        return self._step("stepOut")

    def pause(self):
        if self.state != RUNNING:
            return False
        self.request("pause", {"threadId": self.thread_id or 0})
        return True

    # ------------------------------------------------------------------ просмотр
    def stack(self, callback, levels=100):
        if self.thread_id is None:
            callback([])
            return
        self.request("stackTrace", {"threadId": self.thread_id, "startFrame": 0, "levels": levels},
                     lambda ok, body, _m: callback(body.get("stackFrames", []) if ok else []))

    def scopes(self, frame_id, callback):
        self.request("scopes", {"frameId": frame_id},
                     lambda ok, body, _m: callback(body.get("scopes", []) if ok else []))

    def variables(self, ref, callback):
        self.request("variables", {"variablesReference": ref},
                     lambda ok, body, _m: callback(body.get("variables", []) if ok else []))

    def evaluate(self, expression, frame_id, callback, context="repl"):
        args = {"expression": expression, "context": context}
        if frame_id is not None:
            args["frameId"] = frame_id
        self.request("evaluate", args,
                     lambda ok, body, message: callback(ok, body.get("result", "") if ok else message))

    # ------------------------------------------------------------------ завершение
    def stop(self, wait_ms=3000):
        """Завершить программу и адаптер (``disconnect`` с ``terminateDebuggee``)."""
        if self._closing:
            return
        self._closing = True
        if self.running:
            self.request("disconnect", {"terminateDebuggee": True, "restart": False})
            self.proc.closeWriteChannel()
            if not self.proc.waitForFinished(wait_ms):
                self.proc.kill()
                self.proc.waitForFinished(2000)
        self._end("")

    def _finished(self, code, _status):
        reason = "" if self._closing else (self.stderr.decode("utf-8", "replace").strip()[-500:]
                                           or _t(f"адаптер отладки завершился с кодом {code}"))
        self._end(reason)

    def _end(self, reason):
        if self.state == ENDED:
            return
        self._callbacks.clear()
        self.state = ENDED
        self.state_changed.emit(ENDED)
        self.ended.emit(reason)
