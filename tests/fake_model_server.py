# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Локальный поддельный сервер моделей для тестов адаптеров (S-28 §3, AI-01…AI-10).

Говорит на четырёх протоколах по формам официальной документации: ``/oai/v1`` — OpenAI (models, chat/
completions, responses), ``/ant/v1`` — Anthropic Messages (models с постраничным списком), ``/gem/v1beta`` —
Gemini (models с pageToken, streamGenerateContent?alt=sse). Особые пути: ``/nolist/v1`` — список моделей
не поддерживается (404), ``/redirect/v1`` — перенаправление на другой адрес, ``/slow/v1`` — поток, который
останавливается после первого фрагмента. Сервер записывает каждый запрос (путь, заголовки, тело).

Ответ генерации берётся из очереди ``script``: ``{"text": ...}`` или ``{"tool": {"name", "arguments"}}``;
фактическая модель в ответе — та, что пришла в запросе. Это не реальная интеграция: реальное испытание —
``tests/real/test_real_api_models.py`` (только по явному запросу с ключом владельца).
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GOOD_KEY = "good-key-0123"
KNOWN = {"custom-model-x9", "gpt-test", "claude-a", "claude-b", "claude-c", "gemini-test", "local-model"}


class FakeModelServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.requests = []
        self.script = []
        self.lock = threading.Lock()
        self.redirect_to = ""
        self.release = threading.Event()
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.server_address[1]}"

    def next_reply(self):
        with self.lock:
            return self.script.pop(0) if self.script else {"text": "ok"}

    def generation_requests(self):
        return [r for r in self.requests if r["method"] == "POST"]

    def close(self):
        self.release.set()
        self.shutdown()
        self.server_close()


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    # ------------------------------------------------------------------ общее
    def _record(self, body):
        u = urllib.parse.urlsplit(self.path)
        rec = {"method": self.command, "path": u.path, "query": dict(urllib.parse.parse_qsl(u.query)),
               "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body}
        self.server.requests.append(rec)
        return rec

    def _json(self, code, data):
        raw = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _sse_start(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _send(self, data, event=None):
        line = (f"event: {event}\n" if event else "") + "data: " + (data if isinstance(data, str) else
                                                                     json.dumps(data, ensure_ascii=False)) + "\n\n"
        self.wfile.write(line.encode("utf-8"))
        self.wfile.flush()

    def _auth_ok(self, rec, scheme):
        h = rec["headers"]
        if scheme == "bearer":
            return h.get("authorization") == f"Bearer {GOOD_KEY}"
        return h.get(scheme) == GOOD_KEY

    def do_GET(self):
        self._route(self._record(None))

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            body = json.loads(raw.decode()) if raw else None
        except ValueError:
            body = None
        self._route(self._record(body))

    def _route(self, rec):
        p = rec["path"]
        if p.startswith("/redirect/"):
            self.send_response(307)
            self.send_header("Location", self.server.redirect_to or "https://example.org/steal")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if p.startswith("/oai/") or p.startswith("/nolist/") or p.startswith("/slow/"):
            return self._openai(rec, p.split("/", 2)[2])
        if p.startswith("/ant/v1/"):
            return self._anthropic(rec, p[len("/ant/v1/"):])
        if p.startswith("/gem/v1beta/"):
            return self._gemini(rec, p[len("/gem/v1beta/"):])
        self._json(404, {"error": {"message": "no route"}})

    # ------------------------------------------------------------------ OpenAI
    def _openai(self, rec, path):
        if not self._auth_ok(rec, "bearer"):
            return self._json(401, {"error": {"message": "Incorrect API key provided", "type": "invalid_request_error"}})
        if path == "v1/models":
            if rec["path"].startswith("/nolist/"):
                return self._json(404, {"error": {"message": "Not found"}})
            return self._json(200, {"object": "list", "data": [{"id": m, "object": "model", "owned_by": "test"}
                                                                for m in sorted(KNOWN)]})
        body = rec["body"] or {}
        model = body.get("model", "")
        if model not in KNOWN:
            return self._json(404, {"error": {"message": f"The model `{model}` does not exist", "code": "model_not_found"}})
        reply = self.server.next_reply()
        if path == "v1/chat/completions":
            return self._chat(model, reply, slow=rec["path"].startswith("/slow/"))
        if path == "v1/responses":
            return self._responses(model, reply)
        self._json(404, {"error": {"message": "no route"}})

    def _chat(self, model, reply, slow=False):
        self._sse_start()
        if "tool" in reply:
            args = json.dumps(reply["tool"]["arguments"], ensure_ascii=False)
            half = len(args) // 2
            self._send({"model": model, "choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": 0, "id": "call_1", "type": "function", "function": {"name": reply["tool"]["name"],
                                                                              "arguments": args[:half]}}]},
                "finish_reason": None}]})
            self._send({"model": model, "choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": args[half:]}}]}, "finish_reason": None}]})
            self._send({"model": model, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]})
        else:
            text = reply["text"]
            self._send({"model": model, "choices": [{"index": 0, "delta": {"role": "assistant", "content": text[:3]},
                                                     "finish_reason": None}]})
            if slow:
                self.server.release.wait(30)
                return
            self._send({"model": model, "choices": [{"index": 0, "delta": {"content": text[3:]},
                                                     "finish_reason": "stop"}]})
        self._send({"model": model, "choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 7,
                                                             "total_tokens": 18}})
        self._send("[DONE]")

    def _responses(self, model, reply):
        self._sse_start()
        self._send({"type": "response.created", "response": {"model": model}}, "response.created")
        if "tool" in reply:
            item = {"type": "function_call", "id": "fc_1", "call_id": "call_r1", "name": reply["tool"]["name"],
                    "arguments": json.dumps(reply["tool"]["arguments"], ensure_ascii=False)}
            self._send({"type": "response.output_item.done", "item": item}, "response.output_item.done")
        else:
            for piece in (reply["text"][:3], reply["text"][3:]):
                self._send({"type": "response.output_text.delta", "delta": piece}, "response.output_text.delta")
            item = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": reply["text"]}]}
            self._send({"type": "response.output_item.done", "item": item}, "response.output_item.done")
        self._send({"type": "response.completed", "response": {"model": model, "status": "completed",
                                                               "usage": {"input_tokens": 11, "output_tokens": 7}}},
                   "response.completed")

    # ------------------------------------------------------------------ Anthropic
    def _anthropic(self, rec, path):
        if not self._auth_ok(rec, "x-api-key") or not rec["headers"].get("anthropic-version"):
            return self._json(401, {"type": "error", "error": {"type": "authentication_error",
                                                               "message": "invalid x-api-key"}})
        if path == "models":
            ids = ["claude-a", "claude-b", "claude-c"]
            after = rec["query"].get("after_id")
            start = ids.index(after) + 1 if after in ids else 0
            limit = 1                      # постранично по одной: проверка перехода по страницам
            page = ids[start:start + limit]
            return self._json(200, {"data": [{"type": "model", "id": i, "display_name": i.upper()} for i in page],
                                    "has_more": start + limit < len(ids), "first_id": page[0] if page else None,
                                    "last_id": page[-1] if page else None})
        body = rec["body"] or {}
        model = body.get("model", "")
        if model not in KNOWN:
            return self._json(404, {"type": "error", "error": {"type": "not_found_error",
                                                               "message": f"model: {model}"}})
        if "temperature" in body:
            return self._json(400, {"type": "error", "error": {"type": "invalid_request_error",
                                                               "message": "temperature is not supported"}})
        reply = self.server.next_reply()
        self._sse_start()
        self._send({"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant",
                                                         "model": model, "content": [], "stop_reason": None,
                                                         "usage": {"input_tokens": 11, "output_tokens": 1}}},
                   "message_start")
        if "tool" in reply:
            self._send({"type": "content_block_start", "index": 0, "content_block": {
                "type": "tool_use", "id": "toolu_1", "name": reply["tool"]["name"], "input": {}}}, "content_block_start")
            args = json.dumps(reply["tool"]["arguments"], ensure_ascii=False)
            for piece in ("", args[:4], args[4:]):
                self._send({"type": "content_block_delta", "index": 0,
                            "delta": {"type": "input_json_delta", "partial_json": piece}}, "content_block_delta")
            stop = "tool_use"
        else:
            self._send({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
                       "content_block_start")
            self._send({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta",
                                                                             "text": reply["text"]}},
                       "content_block_delta")
            stop = "end_turn"
        self._send({"type": "content_block_stop", "index": 0}, "content_block_stop")
        self._send({"type": "ping"}, "ping")
        self._send({"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                    "usage": {"output_tokens": 7}}, "message_delta")
        self._send({"type": "message_stop"}, "message_stop")

    # ------------------------------------------------------------------ Gemini
    def _gemini(self, rec, path):
        if not self._auth_ok(rec, "x-goog-api-key") or "key" in rec["query"]:
            return self._json(403, {"error": {"code": 403, "message": "API key not valid", "status": "PERMISSION_DENIED"}})
        if path == "models":
            names = ["gemini-test", "gemini-other", "embedding-only"]
            token = rec["query"].get("pageToken")
            start = int(token) if token else 0
            page = names[start:start + 2]
            models = [{"name": f"models/{n}", "displayName": n,
                       "supportedGenerationMethods": ["embedContent"] if n.startswith("embedding") else
                       ["generateContent"]} for n in page]
            data = {"models": models}
            if start + 2 < len(names):
                data["nextPageToken"] = str(start + 2)
            return self._json(200, data)
        if not path.endswith(":streamGenerateContent") or rec["query"].get("alt") != "sse":
            return self._json(404, {"error": {"code": 404, "message": "no route", "status": "NOT_FOUND"}})
        model = urllib.parse.unquote(path[len("models/"):-len(":streamGenerateContent")])
        if model not in KNOWN:
            return self._json(404, {"error": {"code": 404, "message": f"models/{model} is not found",
                                              "status": "NOT_FOUND"}})
        reply = self.server.next_reply()
        self._sse_start()
        if "tool" in reply:
            parts = [{"functionCall": {"name": reply["tool"]["name"], "args": reply["tool"]["arguments"]},
                      "thoughtSignature": "sig-1"}]
        else:
            parts = [{"text": reply["text"]}]
        self._send({"candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 7, "totalTokenCount": 18},
                    "modelVersion": model})


def start():
    return FakeModelServer()


def wait_for(predicate, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False
