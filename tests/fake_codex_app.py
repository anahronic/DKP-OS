# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Поддельный ``codex app-server`` для тестов: JSON-RPC без поля ``jsonrpc`` по stdio.

Повторяет протокол App Server (схема codex-cli 0.160.1): ``initialize`` → ``initialized`` →
``thread/start``/``thread/resume`` → ``turn/start``; запросы ``item/fileChange/requestApproval`` и
``item/commandExecution/requestApproval``; ``turn/interrupt``; уведомления ``item/*``,
``thread/tokenUsage/updated``, ``turn/completed``.

Задание: ``write <файл> <текст>`` — правка файла с разрешения; ``run <команда>`` — команда с
разрешения; ``slow`` — ждать ``turn/interrupt``; иначе — ответ ``echo: <задание> thread=<id>``.
"""
import json
import os
import sys
import threading
import time
import uuid

_out = threading.Lock()
_responses = {}
_cond = threading.Condition()
_interrupted = threading.Event()


def send(msg):
    with _out:
        sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def ask(rid, method, params):
    send({"id": rid, "method": method, "params": params})
    with _cond:
        while rid not in _responses:
            _cond.wait()
        return _responses.pop(rid)


def note(method, params):
    send({"method": method, "params": params})


def run_turn(thread_id, turn_id, prompt, cwd):
    base = {"threadId": thread_id, "turnId": turn_id}
    if prompt == "slow":
        note("item/completed", dict(base, item={"id": "m0", "type": "agentMessage", "text": "working slowly"},
                                    completedAtMs=0))
        _interrupted.wait(60)
        note("turn/completed", {"threadId": thread_id, "turn": {"id": turn_id, "status": "interrupted", "items": []}})
        return
    if prompt.startswith("write "):
        _, name, text = prompt.split(" ", 2)
        path = os.path.join(cwd, name)
        change = {"path": path, "kind": {"type": "add"}, "diff": f"+{text}"}
        item = {"id": "fc1", "type": "fileChange", "changes": [change], "status": "inProgress"}
        note("item/started", dict(base, item=item, startedAtMs=0))
        resp = ask("srv-1", "item/fileChange/requestApproval", dict(base, itemId="fc1", startedAtMs=0))
        decision = (resp.get("result") or {}).get("decision")
        if decision in ("accept", "acceptForSession"):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            note("item/completed", dict(base, item=dict(item, status="completed"), completedAtMs=0))
        else:
            note("item/completed", dict(base, item=dict(item, status="declined"), completedAtMs=0))
    elif prompt.startswith("run "):
        cmd = prompt[4:]
        item = {"id": "ce1", "type": "commandExecution", "command": cmd, "cwd": cwd, "commandActions": [],
                "status": "inProgress"}
        resp = ask("srv-2", "item/commandExecution/requestApproval",
                   dict(base, itemId="ce1", command=cmd, cwd=cwd, reason="needs to run", startedAtMs=0))
        decision = (resp.get("result") or {}).get("decision")
        if decision in ("accept", "acceptForSession"):
            note("item/started", dict(base, item=item, startedAtMs=0))
            note("item/completed", dict(base, item=dict(item, status="completed", exitCode=0,
                                                        aggregatedOutput="ran ok"), completedAtMs=0))
        else:
            note("item/completed", dict(base, item=dict(item, status="declined"), completedAtMs=0))
    else:
        note("item/completed", dict(base, item={"id": "m1", "type": "agentMessage",
                                                "text": f"echo: {prompt} thread={thread_id}"}, completedAtMs=0))
    note("thread/tokenUsage/updated", dict(base, tokenUsage={"total": {"totalTokens": 777, "inputTokens": 700,
                                                                       "outputTokens": 77, "cachedInputTokens": 0,
                                                                       "reasoningOutputTokens": 0},
                                                             "last": {"totalTokens": 777, "inputTokens": 700,
                                                                      "outputTokens": 77, "cachedInputTokens": 0,
                                                                      "reasoningOutputTokens": 0}}))
    note("turn/completed", {"threadId": thread_id, "turn": {"id": turn_id, "status": "completed", "items": [],
                                                            "durationMs": 1200}})


def main():
    state = {"cwd": os.getcwd()}
    for raw in sys.stdin:
        msg = json.loads(raw)
        if "method" not in msg:          # ответ на наш запрос
            with _cond:
                _responses[msg["id"]] = msg
                _cond.notify_all()
            continue
        m, p, rid = msg["method"], msg.get("params") or {}, msg.get("id")
        if m == "initialize":
            assert "jsonrpc" not in msg
            send({"id": rid, "result": {"userAgent": "fake"}})
        elif m == "initialized":
            pass
        elif m in ("thread/start", "thread/resume"):
            state["cwd"] = p.get("cwd") or state["cwd"]
            tid = p.get("threadId") or str(uuid.uuid4())
            state["thread"] = tid
            send({"id": rid, "result": {"thread": {"id": tid}, "model": "fake-codex", "cwd": state["cwd"],
                                        "sandbox": {"type": p.get("sandbox")}, "approvalPolicy": p.get("approvalPolicy")}})
        elif m == "turn/start":
            turn_id = "turn-" + uuid.uuid4().hex[:6]
            send({"id": rid, "result": {"turn": {"id": turn_id, "status": "inProgress", "items": []}}})
            prompt = p["input"][0]["text"]
            threading.Thread(target=run_turn, args=(state["thread"], turn_id, prompt, state["cwd"]), daemon=True).start()
        elif m == "turn/interrupt":
            _interrupted.set()
            send({"id": rid, "result": {}})
        elif rid is not None:
            send({"id": rid, "error": {"code": -32601, "message": "unknown"}})
    time.sleep(0.1)


if __name__ == "__main__":
    main()
