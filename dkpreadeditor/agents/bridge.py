# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Мост подтверждений: локальный TCP-сервер (только 127.0.0.1) для MCP-сервера ``approval_server.py``.

Каждый запрос — одна строка JSON ``{"token", "request": {"tool_name", "input", "tool_use_id"}}``;
ответ — одна строка ``{"behavior": "allow"|"deny", ...}``. Запрос без верного одноразового токена
отклоняется сразу. Если соединение закрыто до ответа (агент остановлен), запрос считается отменённым.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import sys

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QHostAddress, QTcpServer

from .events import ApprovalEndpoint

MAX_REQUEST_BYTES = 8 << 20
SERVER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "approval_server.py")


def console_python():
    """Интерпретатор для MCP-сервера: нужен стандартный ввод и вывод, поэтому python.exe, а не pythonw.exe."""
    exe = sys.executable
    base = os.path.basename(exe).lower()
    if base.startswith("pythonw"):
        cand = os.path.join(os.path.dirname(exe), base.replace("pythonw", "python"))
        if os.path.exists(cand):
            return cand
    return exe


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


class ApprovalBridge(QObject):
    requested = Signal(object)   # ApprovalRequest
    resolved = Signal(object)    # ответ дан
    cancelled = Signal(object)   # соединение закрыто до ответа

    def __init__(self, parent=None):
        super().__init__(parent)
        self.token = secrets.token_hex(24)
        self.server = QTcpServer(self)
        if not self.server.listen(QHostAddress(QHostAddress.LocalHost), 0):
            raise OSError(self.server.errorString())
        self.server.newConnection.connect(self._accept)
        self.pending = []
        self._bufs = {}

    @property
    def port(self):
        return self.server.serverPort()

    def endpoint(self):
        return ApprovalEndpoint(self.port, self.token, console_python(), SERVER_SCRIPT)

    def _accept(self):
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            self._bufs[id(sock)] = b""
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
            sock.write(b'{"behavior": "deny", "message": "invalid token"}\n')
            sock.disconnectFromHost()
            return
        req = ApprovalRequest(self, sock, msg.get("request") if isinstance(msg.get("request"), dict) else {})
        self.pending.append(req)
        self.requested.emit(req)

    def _closed(self, sock):
        for req in list(self.pending):
            if req.sock is sock and not req.answered:
                req.cancelled = True
                self._forget(req)
                self.cancelled.emit(req)
        self._bufs.pop(id(sock), None)
        sock.deleteLater()

    def _forget(self, req):
        if req in self.pending:
            self.pending.remove(req)

    def deny_all(self, message="Остановлено пользователем."):
        for req in list(self.pending):
            req.deny(message)

    def close(self):
        self.deny_all()
        self.server.close()
