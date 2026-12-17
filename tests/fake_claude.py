# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Поддельный ``claude -p`` для тестов (без сети и без учётной записи).

Повторяет формат официального CLI (``stream-json``): ``system/init``, ``assistant`` с ``tool_use``,
``user`` с ``tool_result``, ``rate_limit_event``, ``result``. За разрешением на запись обращается к
MCP-серверу из ``--mcp-config`` так же, как настоящий CLI (``--permission-prompt-tool``).

Задание (стандартный ввод):
* ``write <файл> <текст>`` (можно несколько строк) — записать файл с разрешения пользователя;
* ``slow`` — долгая работа (для проверки остановки);
* иначе — ответ ``echo: <задание> resume=<id>``.
"""
import json
import os
import subprocess
import sys
import time
import uuid


def out(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def arg(name, default=None):
    a = sys.argv
    return a[a.index(name) + 1] if name in a else default


class Mcp:
    def __init__(self, cfg):
        name, srv = next(iter(cfg["mcpServers"].items()))
        env = dict(os.environ, **srv.get("env", {}))
        self.p = subprocess.Popen([srv["command"], *srv.get("args", [])], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, env=env)
        self.n = 0
        self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "fake", "version": "1"}})
        self.p.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        self.p.stdin.flush()

    def call(self, method, params):
        self.n += 1
        self.p.stdin.write((json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params})
                            + "\n").encode())
        self.p.stdin.flush()
        while True:
            msg = json.loads(self.p.stdout.readline())
            if msg.get("id") == self.n:
                return msg

    def approve(self, tool, inp, tid):
        r = self.call("tools/call", {"name": "approve", "arguments": {"tool_name": tool, "input": inp,
                                                                      "tool_use_id": tid}})
        return json.loads(r["result"]["content"][0]["text"])

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=10)


def main():
    prompt = sys.stdin.read().strip()
    sid = arg("--resume") or str(uuid.uuid4())
    out({"type": "system", "subtype": "init", "session_id": sid, "model": arg("--model") or "fake-model",
         "permissionMode": arg("--permission-mode"), "cwd": os.getcwd(), "claude_code_version": "0.0-fake"})
    out({"type": "rate_limit_event", "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.25}})
    cfg = json.loads(arg("--mcp-config")) if arg("--mcp-config") else None
    mcp = Mcp(cfg) if cfg and arg("--permission-prompt-tool") else None
    denials, turns = [], 1
    if prompt.startswith("bash "):
        inp = {"command": prompt[5:], "description": "test command"}
        out({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "toolu_b", "name": "Bash",
                                                            "input": inp}]}})
        ans = mcp.approve("Bash", inp, "toolu_b") if mcp else {"behavior": "deny"}
        ok = ans.get("behavior") == "allow"
        if not ok:
            denials.append({"tool_name": "Bash", "tool_use_id": "toolu_b", "tool_input": inp})
        out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_b",
                                                      "is_error": not ok, "content": "ran" if ok else ans.get("message")}]}})
    elif prompt == "slow":
        out({"type": "assistant", "message": {"content": [{"type": "text", "text": "working slowly"}]}})
        time.sleep(60)
    elif prompt.startswith("write "):
        for k, line in enumerate(prompt.splitlines()):
            _, name, text = line.split(" ", 2)
            path = os.path.join(os.getcwd(), name)
            tid = f"toolu_{k}"
            inp = {"file_path": path, "content": text}
            out({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": "Write",
                                                                "input": inp}]}})
            ans = mcp.approve("Write", inp, tid) if mcp else {"behavior": "deny", "message": "no approval tool"}
            if ans.get("behavior") == "allow":
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid,
                                                              "content": f"File created: {path}"}]}})
            else:
                denials.append({"tool_name": "Write", "tool_use_id": tid, "tool_input": inp})
                out({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid,
                                                              "is_error": True, "content": ans.get("message")}]}})
            turns += 1
        out({"type": "assistant", "message": {"content": [{"type": "text", "text": "**Done** writing."}]}})
    else:
        out({"type": "assistant", "message": {"content": [{"type": "text",
                                                           "text": f"echo: {prompt} resume={arg('--resume')}"}]}})
    if mcp:
        mcp.close()
    out({"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "total_cost_usd": 0.0012,
         "num_turns": turns, "duration_ms": 1500, "result": "ok", "permission_denials": denials})


if __name__ == "__main__":
    main()
