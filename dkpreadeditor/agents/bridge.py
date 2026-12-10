# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Мост агента: локальный TCP-сервер (только 127.0.0.1) для MCP-серверов ``approval_server.py``
(подтверждения) и ``mcp_server.py`` (инструменты DKP OS, 2H).

Каждый запрос — одна строка JSON с одноразовым токеном; ответ — одна строка JSON:
* подтверждение: ``{"token", "request": {"tool_name", "input", "tool_use_id"}}`` →
  ``{"behavior": "allow"|"deny", ...}``;
* инструмент: ``{"token", "agent", "op": "list"|"call"|"cancel", ...}`` → ответ ``agents/tools.py``.
Запрос без верного токена отклоняется сразу. Если соединение закрыто до ответа (агент остановлен),
запрос считается отменённым.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import sys

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QHostAddress, QTcpServer

from .events import ApprovalEndpoint

MAX_REQUEST_BYTES = 8 << 20
SERVER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "approval_server.py")
TOOLS_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_server.py")


def console_python():
    """Интерпретатор для MCP-сервера: нужен стандартный ввод и вывод, поэтому python.exe, а не pythonw.exe."""
    exe = sys.executable
    base = os.path.basename(exe).lower()
    if base.startswith("pythonw"):
        cand = os.path.join(os.path.dirname(exe), base.replace("pythonw", "python"))
        if os.path.exists(cand):
            return cand
    return exe


POLL_MS = 250       # проверка входящих соединений и данных без уведомления Qt (DKP-BUG-016)

class ApprovalRequest:
    def __init__(self, bridge, sock, request):
        self.bridge = bridge
        self.sock = sock
        self.tool_name = str(request.get("tool_name") or "")
        self.input = request.get("input") if isinstance(request.get("input"), dict) else {}
        self.tool_use_id = request.get("tool_use_id")
        self.answered = False
        self.cancelled = False

    def allow(self, updated_input=None):
        ans = {"behavior": "allow"}
        if updated_input is not None:
            ans["updatedInput"] = updated_input
        return self._reply(ans)

    def deny(self, message=""):
        return self._reply({"behavior": "deny", "message": message or "Отклонено пользователем DKP OS."})

    def _reply(self, answer):
        if self.answered or self.cancelled:
            return False
        self.answered = True
        try:
            self.sock.write((json.dumps(answer, ensure_ascii=False) + "\n").encode("utf-8"))
            self.sock.flush()
            self.sock.disconnectFromHost()
        except RuntimeError:  # сокет уже удалён
            pass
        self.bridge._forget(self)
        self.bridge.resolved.emit(self)
        return True


class ToolCall:
    """Операция MCP-сервера инструментов: ``op`` — list, call или cancel."""

    def __init__(self, bridge, sock, msg):
        self.bridge = bridge
        self.sock = sock
        self.op = str(msg.get("op") or "")
        self.agent = str(msg.get("agent") or "agent")[:64]
        self.name = str(msg.get("name") or "")
        self.arguments = msg.get("arguments") if isinstance(msg.get("arguments"), dict) else {}
        self.request_id = str(msg.get("request_id") or "")
        self.answered = False
        self.cancelled = False

    def reply(self, answer: dict):
        if self.answered or self.cancelled:
            return False
        self.answered = True
        try:
            self.sock.write((json.dumps(answer, ensure_ascii=False, default=str) + "\n").encode("utf-8"))
            self.sock.flush()
            self.sock.disconnectFromHost()
        except RuntimeError:
            pass
        self.bridge._forget(self)
        return True


class ApprovalBridge(QObject):
    requested = Signal(object)   # ApprovalRequest
    resolved = Signal(object)    # ответ дан
    cancelled = Signal(object)   # соединение закрыто до ответа
    tool_request = Signal(object)    # ToolCall (MCP-сервер инструментов DKP OS)
    tool_cancelled = Signal(object)  # соединение вызова инструмента закрыто до ответа

    def __init__(self, parent=None):
        super().__init__(parent)
        self.token = secrets.token_hex(24)
        self.server = QTcpServer(self)
        if not self.server.listen(QHostAddress(QHostAddress.LocalHost), 0):
            raise OSError(self.server.errorString())
        self.server.newConnection.connect(self._accept)
        self.pending = []
        self._bufs = {}
        self._socks = []
        # DKP-BUG-016: в длинном сеансе уведомление о входящем соединении могло не прийти (соединение
        # принято ОС, newConnection нет) — запрос агента ждал бы без конца. Неблокирующая проверка по
        # таймеру принимает такие соединения и дочитывает данные; одно уведомление больше не обязательно.
        self._poll = QTimer(self)
        self._poll.setInterval(POLL_MS)
        self._poll.timeout.connect(self._poll_once)
        self._poll.start()

    @property
    def port(self):
        return self.server.serverPort()

    def endpoint(self, tools=False):
        """Куда агенту обращаться; ``tools`` — подключить и MCP-сервер инструментов DKP OS."""
        return ApprovalEndpoint(self.port, self.token, console_python(), SERVER_SCRIPT,
                                TOOLS_SCRIPT if tools else "")

    def _accept(self):
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            self._bufs[id(sock)] = b""
            self._socks.append(sock)
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(lambda s=sock: self._closed(s))

    def _read(self, sock):
        buf = self._bufs.get(id(sock), b"") + bytes(sock.readAll())
        if len(buf) > MAX_REQUEST_BYTES:
            sock.abort()
            return
        if b"\n" not in buf:
            self._bufs[id(sock)] = buf
            return
        line = buf.split(b"\n", 1)[0]
        self._bufs[id(sock)] = b""
        try:
            msg = json.loads(line.decode("utf-8"))
        except ValueError:
            sock.abort()
            return
        if not isinstance(msg, dict) or not hmac.compare_digest(str(msg.get("token", "")), self.token):
            sock.write(b'{"behavior": "deny", "ok": false, "error": {"code": "permission_denied", '
                       b'"message": "invalid token"}, "message": "invalid token"}\n')
            sock.disconnectFromHost()
            return
        if "op" in msg:
            call = ToolCall(self, sock, msg)
            self.pending.append(call)
            self.tool_request.emit(call)
            return
        req = ApprovalRequest(self, sock, msg.get("request") if isinstance(msg.get("request"), dict) else {})
        self.pending.append(req)
        self.requested.emit(req)

    def _poll_once(self):
        if self.server.isListening() and self.server.waitForNewConnection(0):
            self._accept()             # обычно уже вызван сигналом newConnection
        for sock in list(self._socks):
            try:
                if sock.bytesAvailable() > 0 or sock.waitForReadyRead(0):
                    self._read(sock)
            except RuntimeError:      # сокет уже удалён Qt
                self._socks.remove(sock)

    def _closed(self, sock):
        for req in list(self.pending):
            if req.sock is sock and not req.answered:
                req.cancelled = True
                self._forget(req)
                (self.tool_cancelled if isinstance(req, ToolCall) else self.cancelled).emit(req)
        self._bufs.pop(id(sock), None)
        if sock in self._socks:
            self._socks.remove(sock)
        sock.deleteLater()

    def _forget(self, req):
        if req in self.pending:
            self.pending.remove(req)

    def deny_all(self, message="Остановлено пользователем."):
        for req in list(self.pending):
            if isinstance(req, ToolCall):
                req.reply({"ok": False, "error": {"code": "cancelled", "message": message}})
            else:
                req.deny(message)

    def close(self):
        self.deny_all()
        self._poll.stop()
        self.server.close()
