# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""MCP-сервер подтверждений для Claude Code (``--permission-prompt-tool``).

Claude Code запускает этот скрипт как MCP-сервер (stdio, JSON-RPC 2.0 построчно) и вызывает его
единственный инструмент ``approve`` каждый раз, когда агенту нужно разрешение (правка файла, команда
оболочки и т. п.). Скрипт передаёт запрос в DKP OS через локальное TCP-соединение (127.0.0.1, порт и
одноразовый токен — из переменных окружения ``DKP_APPROVAL_PORT`` и ``DKP_APPROVAL_TOKEN``) и ждёт
решения пользователя. Ответ Claude Code — один текстовый блок ``{"behavior": "allow"}`` или
``{"behavior": "deny", "message": "..."}`` (документация Claude Code, errors → «Permission prompt
tool returned an invalid result»).

Если DKP OS недоступна, запрос отклоняется. Скрипт не импортирует пакет DKP OS и запускается
интерпретатором в изолированном режиме (``python -I``).
"""
import json
import os
import socket
import sys
import threading

SERVER_NAME = "dkp_os_approval"
TOOL_NAME = "approve"
PROTOCOL_VERSION = "2025-06-18"

TOOL = {
    "name": TOOL_NAME,
    "description": "Ask the DKP OS user to allow or deny a tool call.",
    "inputSchema": {"type": "object", "additionalProperties": True,
                    "properties": {"tool_name": {"type": "string"}, "input": {"type": "object"},
                                   "tool_use_id": {"type": "string"}}},
}

_out_lock = threading.Lock()


def _send(msg):
    data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
    with _out_lock:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def ask_host(arguments, port=None, token=None, timeout=10):
    """Передать запрос DKP OS и дождаться решения пользователя."""
    port = int(port or os.environ["DKP_APPROVAL_PORT"])
    token = token or os.environ["DKP_APPROVAL_TOKEN"]
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
        s.settimeout(None)  # решение пользователя ждём сколько потребуется
        s.sendall((json.dumps({"token": token, "request": arguments}, ensure_ascii=False) + "\n").encode("utf-8"))
        line = s.makefile("rb").readline()
    answer = json.loads(line.decode("utf-8")) if line else None
    return normalize(answer)


def normalize(answer):
    """Ответ в форме, которую принимает Claude Code; всё непонятное — отказ."""
    if not isinstance(answer, dict) or answer.get("behavior") not in ("allow", "deny"):
        return {"behavior": "deny", "message": "DKP OS did not return a decision."}
    if answer["behavior"] == "allow":
        out = {"behavior": "allow"}
        if isinstance(answer.get("updatedInput"), dict):
            out["updatedInput"] = answer["updatedInput"]
        return out
    return {"behavior": "deny", "message": str(answer.get("message") or "Denied by the user in DKP OS.")}


def _call(mid, arguments):
    try:
        answer = ask_host(arguments)
    except Exception as e:  # noqa: BLE001 — нет связи с DKP OS: безопасный ответ — отказ
        answer = {"behavior": "deny", "message": f"DKP OS approval is unavailable: {e}"}
    _send({"jsonrpc": "2.0", "id": mid,
           "result": {"content": [{"type": "text", "text": json.dumps(answer, ensure_ascii=False)}]}})


def handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL_VERSION
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": version, "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": "1.0"}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": [TOOL]}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/call":
        params = msg.get("params") or {}
        if params.get("name") != TOOL_NAME:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
        # решение может ждать пользователя долго: параллельные запросы не блокируют друг друга
        threading.Thread(target=_call, args=(mid, params.get("arguments") or {}), daemon=True).start()
        return None
    if mid is not None:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return None  # уведомления (notifications/initialized и др.)


def main():
    for raw in sys.stdin.buffer:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            _send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        reply = handle(msg)
        if reply is not None:
            _send(reply)


if __name__ == "__main__":
    main()
