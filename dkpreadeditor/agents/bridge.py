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

DKP-BUG-016: соединения принимает и читает отдельный поток (``select``), а не уведомления сокетов Qt. В длинном
сеансе Qt переставал сообщать о новых соединениях (соединение принято ОС, ``newConnection`` нет) — запрос
агента ждал без конца. Готовый запрос передаётся в поток интерфейса сигналом через очередь событий.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import select
import socket
import sys
import threading

from PySide6.QtCore import QObject, Qt, Signal

from .events import ApprovalEndpoint

MAX_REQUEST_BYTES = 8 << 20
POLL_S = 0.2
SERVER_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "approval_server.py")
TOOLS_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mcp_server.py")
_INVALID_TOKEN = (b'{"behavior": "deny", "ok": false, "error": {"code": "permission_denied", '
                  b'"message": "invalid token"}, "message": "invalid token"}\n')


def console_python():
    """Интерпретатор для MCP-сервера: нужен стандартный ввод и вывод, поэтому python.exe, а не pythonw.exe."""
    exe = sys.executable
    base = os.path.basename(exe).lower()
    if base.startswith("pythonw"):
        cand = os.path.join(os.path.dirname(exe), base.replace("pythonw", "python"))
        if os.path.exists(cand):
            return cand
    return exe


class _Conn:
    """Соединение MCP-сервера: читает поток моста, отвечает поток интерфейса (под блокировкой)."""

    def __init__(self, sock):
        self.sock = sock
        self.buf = b""
        self.lock = threading.Lock()
        self.closed = False
        self.waiting = False        # запрос получен, ответа ещё нет

    def reply(self, data: bytes) -> bool:
        with self.lock:
            if self.closed:
                return False
            try:
                self.sock.sendall(data)
            except OSError:
                pass
            self._close_locked()
            return True

    def close(self):
        with self.lock:
            self._close_locked()

    def _close_locked(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class ApprovalRequest:
    def __init__(self, bridge, sock, request):
        self.bridge = bridge
        self.sock = sock            # _Conn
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
        self.sock.reply((json.dumps(answer, ensure_ascii=False) + "\n").encode("utf-8"))
        self.bridge._forget(self)
        self.bridge.resolved.emit(self)
        return True


class ToolCall:
    """Операция MCP-сервера инструментов: ``op`` — list, call или cancel."""

    def __init__(self, bridge, sock, msg):
        self.bridge = bridge
        self.sock = sock            # _Conn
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
        self.sock.reply((json.dumps(answer, ensure_ascii=False, default=str) + "\n").encode("utf-8"))
        self.bridge._forget(self)
        return True


class ApprovalBridge(QObject):
    requested = Signal(object)   # ApprovalRequest
    resolved = Signal(object)    # ответ дан
    cancelled = Signal(object)   # соединение закрыто до ответа
    tool_request = Signal(object)    # ToolCall (MCP-сервер инструментов DKP OS)
    tool_cancelled = Signal(object)  # соединение вызова инструмента закрыто до ответа
    _incoming = Signal(object)   # (соединение, сообщение) — из потока моста
    _gone = Signal(object)       # соединение закрыто клиентом

    def __init__(self, parent=None):
        super().__init__(parent)
        self.token = secrets.token_hex(24)
        self.pending = []
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(16)
        self._port = self._listener.getsockname()[1]
        self._conns: list[_Conn] = []
        self._stop = threading.Event()
        self._incoming.connect(self._dispatch, Qt.QueuedConnection)
        self._gone.connect(self._closed, Qt.QueuedConnection)
        self._thread = threading.Thread(target=self._serve, name="dkp-approval-bridge", daemon=True)
        self._thread.start()

    @property
    def port(self):
        return self._port

    def endpoint(self, tools=False):
        """Куда агенту обращаться; ``tools`` — подключить и MCP-сервер инструментов DKP OS."""
        return ApprovalEndpoint(self.port, self.token, console_python(), SERVER_SCRIPT,
                                TOOLS_SCRIPT if tools else "")

    # ------------------------------------------------------------------ поток моста
    def _serve(self):
        while not self._stop.is_set():
            conns = [c for c in self._conns if not c.closed]
            self._conns = conns
            try:
                ready, _, _ = select.select([self._listener, *(c.sock for c in conns)], [], [], POLL_S)
            except (OSError, ValueError):
                if self._stop.is_set():
                    return
                continue            # сокет закрыли из потока интерфейса — список обновится
            for s in ready:
                if s is self._listener:
                    self._accept()
                else:
                    conn = next((c for c in conns if c.sock is s), None)
                    if conn is not None:
                        self._read(conn)

    def _accept(self):
        try:
            sock, _addr = self._listener.accept()
        except OSError:
            return
        sock.setblocking(False)
        self._conns.append(_Conn(sock))

    def _read(self, conn: _Conn):
        try:
            data = conn.sock.recv(65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            if not conn.closed:
                conn.close()
                self._gone.emit(conn)
            return
        if conn.waiting:
            return                  # второй запрос в том же соединении протоколом не предусмотрен
        conn.buf += data
        if len(conn.buf) > MAX_REQUEST_BYTES:
            conn.close()
            self._gone.emit(conn)
            return
        if b"\n" not in conn.buf:
            return
        line, conn.buf = conn.buf.split(b"\n", 1)[0], b""
        try:
            msg = json.loads(line.decode("utf-8"))
        except ValueError:
            conn.close()
            return
        if not isinstance(msg, dict) or not hmac.compare_digest(str(msg.get("token", "")), self.token):
            conn.reply(_INVALID_TOKEN)
            return
        conn.waiting = True
        self._incoming.emit((conn, msg))

    # ------------------------------------------------------------------ поток интерфейса
    def _dispatch(self, item):
        conn, msg = item
        if conn.closed:
            return
        if "op" in msg:
            call = ToolCall(self, conn, msg)
            self.pending.append(call)
            self.tool_request.emit(call)
            return
        req = ApprovalRequest(self, conn, msg.get("request") if isinstance(msg.get("request"), dict) else {})
        self.pending.append(req)
        self.requested.emit(req)

    def _closed(self, conn):
        for req in list(self.pending):
            if req.sock is conn and not req.answered:
                req.cancelled = True
                self._forget(req)
                (self.tool_cancelled if isinstance(req, ToolCall) else self.cancelled).emit(req)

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
        self._stop.set()
        try:
            self._listener.close()
        except OSError:
            pass
        for c in list(self._conns):
            c.close()
        self._thread.join(2)
