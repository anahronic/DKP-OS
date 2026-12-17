# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""MCP-сервер инструментов DKP OS (Phase 2, 2H): команды реестра DKP OS как инструменты агента.

Агент (Claude Code — ``--mcp-config``, Codex — ``mcp_servers``) запускает этот скрипт как MCP-сервер
(stdio, JSON-RPC 2.0 построчно). Скрипт **ничего не решает и не исполняет сам**: ``tools/list``,
``tools/call`` и отмену (``notifications/cancelled``) он передаёт в DKP OS через локальный мост
(127.0.0.1, порт и одноразовый токен — ``DKP_APPROVAL_PORT``, ``DKP_APPROVAL_TOKEN``; имя агента —
``DKP_MCP_AGENT``). Видимость, права, подтверждение пользователя, проверка параметров, исполнение,
ограничение объёма ответа и аудит — на стороне DKP OS (``agents/tools.py``).

Если DKP OS недоступна, список инструментов пуст, а вызов завершается ошибкой. Скрипт не
импортирует пакет DKP OS и запускается интерпретатором в изолированном режиме (``python -I``).
"""
import json
import os
import socket
import sys
import threading

SERVER_NAME = "dkp_os"
PROTOCOL_VERSION = "2025-06-18"
MAX_ANSWER_BYTES = 4 << 20
INSTRUCTIONS = ("Tools of the DKP OS application (Code Studio, Git, debugger, terminal). Each call is checked "
                "by DKP OS against the user's policy; calls with side effects may wait for the user's approval.")

_out_lock = threading.Lock()


def _send(msg):
    data = (json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8")
    with _out_lock:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


def ask_host(payload, port=None, token=None, timeout=10):
    """Передать операцию DKP OS и дождаться ответа (вызов может ждать подтверждения пользователя)."""
    port = int(port or os.environ["DKP_APPROVAL_PORT"])
    token = token or os.environ["DKP_APPROVAL_TOKEN"]
    msg = {"token": token, "agent": os.environ.get("DKP_MCP_AGENT", "agent"), **payload}
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
        s.settimeout(None)
        s.sendall((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        line = s.makefile("rb").readline(MAX_ANSWER_BYTES + 1)
    if not line or len(line) > MAX_ANSWER_BYTES:
        raise OSError("DKP OS did not answer")
    answer = json.loads(line.decode("utf-8"))
    if not isinstance(answer, dict):
        raise OSError("invalid answer from DKP OS")
    return answer


def call_result(answer):
    """Ответ DKP OS на ``tools/call`` → результат MCP (ошибки инструмента — ``isError``, не JSON-RPC)."""
    if not isinstance(answer, dict) or not answer.get("ok"):
        err = (answer or {}).get("error") if isinstance(answer, dict) else None
        err = err if isinstance(err, dict) else {"code": "unavailable", "message": "DKP OS did not answer"}
        text = f"{err.get('code', 'failed')}: {err.get('message', '')}"
        return {"content": [{"type": "text", "text": text}], "isError": True}
    text = answer.get("text", "")
    out = {"content": [{"type": "text", "text": text}], "isError": False}
    if isinstance(answer.get("structured"), dict):
        out["structuredContent"] = answer["structured"]
    return out


def _call(mid, params):
    try:
        answer = ask_host({"op": "call", "name": str(params.get("name") or ""),
                           "arguments": params.get("arguments") if isinstance(params.get("arguments"), dict) else {},
                           "request_id": str(mid)})
    except Exception as e:  # noqa: BLE001 — нет связи с DKP OS: инструмент недоступен
        answer = {"ok": False, "error": {"code": "unavailable", "message": f"DKP OS is unavailable: {e}"}}
    _send({"jsonrpc": "2.0", "id": mid, "result": call_result(answer)})


def _list(mid):
    try:
        tools = ask_host({"op": "list"}).get("tools")
    except Exception:  # noqa: BLE001
        tools = []
    _send({"jsonrpc": "2.0", "id": mid, "result": {"tools": tools if isinstance(tools, list) else []}})


def _cancel(request_id):
    try:
        ask_host({"op": "cancel", "request_id": str(request_id)})
    except Exception:  # noqa: BLE001
        pass


def handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if method == "initialize":
        version = params.get("protocolVersion") or PROTOCOL_VERSION
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": "1.0"}, "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        threading.Thread(target=_list, args=(mid,), daemon=True).start()
        return None
    if method == "tools/call":
        # вызов может ждать решения пользователя: параллельные вызовы не блокируют друг друга
        threading.Thread(target=_call, args=(mid, params), daemon=True).start()
        return None
    if method == "notifications/cancelled":
        threading.Thread(target=_cancel, args=(params.get("requestId"),), daemon=True).start()
        return None
    if mid is not None:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return None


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
        if not isinstance(msg, dict):
            continue
        reply = handle(msg)
        if reply is not None:
            _send(reply)


if __name__ == "__main__":
    main()
