# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Поддельный языковой сервер для тестов клиента LSP (stdio, кадры Content-Length).

Поведение детерминировано:
* диагностика — каждое «BAD» в тексте: ошибка «bad token», каждое «WARN»: предупреждение;
  колонки — в единицах UTF-16, как в протоколе;
* hover — «doc:<слово>»; definition — строка ``def <слово>`` в открытых документах;
* completion — alpha, beta, gamma (триггер — точка);
* строка ``CRASH`` в тексте — аварийное завершение с сообщением в stderr;
* после ``initialized`` сервер запрашивает ``workspace/configuration`` и записывает ответ;
* журнал методов клиента — в файл из первого аргумента (JSON по строке).
"""
import json
import re
import sys

LOG = sys.argv[1] if len(sys.argv) > 1 else None
docs = {}
out = sys.stdout.buffer
inp = sys.stdin.buffer


def log(entry):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def send(msg):
    body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    out.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    out.flush()


def read():
    length = None
    while True:
        line = inp.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"content-length":
            length = int(value.strip())
    return json.loads(inp.read(length).decode("utf-8"))


def u16(s):
    return len(s.encode("utf-16-le")) // 2


def from_u16(s, col):
    n = 0
    for i, ch in enumerate(s):
        if n >= col:
            return i
        n += 2 if ord(ch) > 0xFFFF else 1
    return len(s)


def diagnostics(uri):
    out_ = []
    for ln, line in enumerate(docs[uri].split("\n")):
        for token, sev, msg in (("BAD", 1, "bad token"), ("WARN", 2, "warning token")):
            for m in re.finditer(token, line):
                out_.append({"range": {"start": {"line": ln, "character": u16(line[:m.start()])},
                                       "end": {"line": ln, "character": u16(line[:m.end()])}},
                             "severity": sev, "message": msg, "source": "fake"})
    send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
          "params": {"uri": uri, "diagnostics": out_}})


def word_at(uri, pos):
    lines = docs.get(uri, "").split("\n")
    if pos["line"] >= len(lines):
        return ""
    line = lines[pos["line"]]
    i = from_u16(line, pos["character"])
    start = i
    while start > 0 and (line[start - 1].isalnum() or line[start - 1] == "_"):
        start -= 1
    end = i
    while end < len(line) and (line[end].isalnum() or line[end] == "_"):
        end += 1
    return line[start:end]


def check_crash(uri):
    if "\nCRASH" in "\n" + docs[uri]:
        sys.stderr.write("fake server crashed on purpose\n")
        sys.stderr.flush()
        sys.exit(3)


def main():
    while True:
        msg = read()
        if msg is None:
            return
        method = msg.get("method")
        params = msg.get("params") or {}
        if method:
            log({"method": method, "params": params})
        elif msg.get("id") == "cfg-1":
            log({"configuration": msg.get("result")})
            continue
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": msg["id"], "result": {"capabilities": {
                "textDocumentSync": 1, "hoverProvider": True, "definitionProvider": True,
                "completionProvider": {"triggerCharacters": ["."]}}}})
        elif method == "initialized":
            send({"jsonrpc": "2.0", "id": "cfg-1", "method": "workspace/configuration",
                  "params": {"items": [{"section": "pylsp.plugins.pyflakes"}]}})
        elif method == "textDocument/didOpen":
            td = params["textDocument"]
            docs[td["uri"]] = td["text"]
            check_crash(td["uri"])
            diagnostics(td["uri"])
        elif method == "textDocument/didChange":
            uri = params["textDocument"]["uri"]
            docs[uri] = params["contentChanges"][-1]["text"]
            check_crash(uri)
            diagnostics(uri)
        elif method == "textDocument/didClose":
            docs.pop(params["textDocument"]["uri"], None)
        elif method == "textDocument/hover":
            word = word_at(params["textDocument"]["uri"], params["position"])
            send({"jsonrpc": "2.0", "id": msg["id"],
                  "result": {"contents": {"kind": "plaintext", "value": f"doc:{word}"}} if word else None})
        elif method == "textDocument/definition":
            word = word_at(params["textDocument"]["uri"], params["position"])
            result = None
            for uri, text in docs.items():
                for ln, line in enumerate(text.split("\n")):
                    m = re.match(r"\s*def (\w+)", line)
                    if word and m and m.group(1) == word:
                        col = u16(line[:m.start(1)])
                        result = [{"uri": uri, "range": {"start": {"line": ln, "character": col},
                                                         "end": {"line": ln, "character": col + u16(word)}}}]
            send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
        elif method == "textDocument/completion":
            send({"jsonrpc": "2.0", "id": msg["id"], "result": {"isIncomplete": False, "items": [
                {"label": "alpha"}, {"label": "beta", "insertText": "beta"},
                {"label": "gamma(x)", "insertText": "gamma"}]}})
        elif method == "shutdown":
            send({"jsonrpc": "2.0", "id": msg["id"], "result": None})
        elif method == "exit":
            return
        elif "id" in msg and method:
            send({"jsonrpc": "2.0", "id": msg["id"], "result": None})


if __name__ == "__main__":
    main()
