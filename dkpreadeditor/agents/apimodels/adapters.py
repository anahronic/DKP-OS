# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Адаптеры API внешних моделей (S-28 §3, D-090): общий контракт поверх официальных протоколов.

Контракт адаптера:

* ``capabilities(profile)`` — что адаптер умеет (список моделей, поток, инструменты, рассуждение);
  отсутствующее помечено явно;
* ``list_models(profile, key, cancel)`` — список моделей поставщика (с переходом по страницам там, где он
  есть); ``ListingUnsupported`` — список недоступен (ручной ввод Model ID остаётся рабочим);
* ``stream(profile, key, system, messages, tools, cancel)`` — один запрос генерации с потоком: события
  ``("text", str)``, ``("tool_call", {id, name, arguments})``, ``("usage", {...})``, ``("model", id)``,
  ``("stop", причина)``, ``("raw", данные для повтора в следующем запросе)``;
* ошибки — ``ApiError`` с кодом (``auth``, ``model_not_found``, ``rate_limit``, ``quota``, ``bad_request``,
  ``server``, ``timeout``, ``malformed``, ``cancelled``, ``refused``, ``redirect``, ``tls``, ``network``).

Разговор во внутреннем виде: ``{"role": "user", "text"}``, ``{"role": "assistant", "text", "tool_calls":
[{id, name, arguments}], "raw": {адаптер: данные}}``, ``{"role": "tool", "tool_call_id", "name", "content",
"is_error"}``. Повторных запросов генерации адаптер не делает: неоднозначная ошибка возвращается
пользователю, потенциально платный запрос сам не повторяется.

Новый протокол подключается без правки интерфейса: класс с этим контрактом и ``register_adapter``.
Модуль не импортирует Qt.
"""
from __future__ import annotations

import json
import urllib.parse

from ...core import egress

VERSION = "1.0"


class ApiError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class ListingUnsupported(ApiError):
    def __init__(self, message="точка доступа не отдаёт список моделей — введите Model ID вручную"):
        super().__init__("unsupported", message)


def _error_text(data) -> str:
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("status") or err.get("type") or "")[:500]
        if isinstance(err, str):
            return err[:500]
        return str(data.get("message") or "")[:500]
    return ""


def http_error(status: int, body: bytes, model: str = "") -> ApiError:
    try:
        data = json.loads(body.decode("utf-8")) if body else {}
    except (UnicodeDecodeError, ValueError):
        data = {}
    text = _error_text(data) or f"HTTP {status}"
    low = text.lower()
    if status in (401, 403):
        return ApiError("auth", f"доступ отклонён поставщиком (HTTP {status}): {text}", status)
    if status == 404:
        if model:
            return ApiError("model_not_found", f"модель «{model}» недоступна у поставщика (HTTP 404): {text}. "
                                               "Другая модель не подставляется.", status)
        return ApiError("not_found", f"адрес не найден (HTTP 404): {text}", status)
    if status == 429 or status == 402:
        code = "quota" if ("quota" in low or "billing" in low or "credit" in low or status == 402) else "rate_limit"
        return ApiError(code, f"ограничение поставщика (HTTP {status}): {text}. Запрос не повторяется "
                              "автоматически.", status)
    if status in (400, 413, 422):
        if model and ("model" in low and ("not found" in low or "does not exist" in low or "invalid" in low)):
            return ApiError("model_not_found", f"модель «{model}» не принята поставщиком: {text}", status)
        return ApiError("bad_request", f"запрос отклонён (HTTP {status}): {text}", status)
    return ApiError("server", f"ошибка поставщика (HTTP {status}): {text}", status)


def egress_error(e: egress.EgressError) -> ApiError:
    return ApiError(e.code, e.message)


def _loads(text: str):
    try:
        return json.loads(text)
    except ValueError:
        raise ApiError("malformed", "поток содержит не JSON") from None


def _args(text) -> dict:
    if isinstance(text, dict):
        return text
    if not text:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        raise ApiError("malformed", "аргументы вызова инструмента — не JSON") from None
    if not isinstance(value, dict):
        raise ApiError("malformed", "аргументы вызова инструмента — не объект")
    return value


class Adapter:
    ID = ""
    NAME = ""
    DEFAULT_URL = ""
    DEFAULT_AUTH = "bearer"
    LISTING = True
    TOOLS = True
    REASONING = False

    def capabilities(self, profile) -> dict:
        return {"list_models": self.LISTING, "stream": True, "tools": bool(self.TOOLS and profile.tools),
                "reasoning": self.REASONING, "cancel": True, "usage": True}

    # ------------------------------------------------------------------ транспорт
    def _ep(self, profile):
        try:
            return egress.endpoint(profile.base_url, profile.allow_private)
        except egress.EgressError as e:
            raise egress_error(e) from None

    def url(self, profile, path: str, query: dict | None = None) -> str:
        base = profile.base_url.rstrip("/")
        q = ("?" + urllib.parse.urlencode(query)) if query else ""
        return f"{base}/{path.lstrip('/')}{q}"

    def headers(self, profile, key: str) -> dict:
        h = {"Accept": "application/json"}
        if profile.auth == "bearer" and key:
            h["Authorization"] = f"Bearer {key}"
        elif profile.auth == "x-api-key" and key:
            h["x-api-key"] = key
        elif profile.auth == "x-goog-api-key" and key:
            h["x-goog-api-key"] = key
        return h

    def _request(self, method, profile, key, path, *, query=None, body=None, cancel=None, model="",
                 accept=None):
        ep = self._ep(profile)
        hdrs = self.headers(profile, key)
        if accept:
            hdrs["Accept"] = accept
        try:
            resp = egress.request(method, self.url(profile, path, query), ep, headers=hdrs, body=body,
                                  timeout=profile.timeout, cancel=cancel)
        except egress.EgressError as e:
            raise egress_error(e) from None
        if resp.status >= 400:
            try:
                data = resp.read_bytes(1 << 20)
            except egress.EgressError:
                data = b""
            resp.close()
            raise http_error(resp.status, data, model)
        return resp

    def _get_json(self, profile, key, path, query=None, cancel=None, model=""):
        resp = self._request("GET", profile, key, path, query=query, cancel=cancel, model=model)
        try:
            return resp.json()
        except egress.EgressError as e:
            raise egress_error(e) from None
        finally:
            resp.close()

    def _events(self, resp):
        try:
            yield from resp.sse()
        except egress.EgressError as e:
            raise egress_error(e) from None
        finally:
            resp.close()

    # ------------------------------------------------------------------ контракт
    def list_models(self, profile, key, cancel=None, max_pages: int = 20) -> list[dict]:
        raise ListingUnsupported()

    def stream(self, profile, key, system, messages, tools, cancel=None):
        raise NotImplementedError


# ---------------------------------------------------------------------- OpenAI-совместимые
def _openai_list(adapter, profile, key, cancel):
    try:
        data = adapter._get_json(profile, key, "models", cancel=cancel)
    except ApiError as e:
        if e.status in (404, 405, 501):
            raise ListingUnsupported() from None
        raise
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ListingUnsupported("ответ списка моделей не в формате OpenAI (data[])")
    out = []
    for m in items:
        if isinstance(m, dict) and isinstance(m.get("id"), str):
            out.append({"id": m["id"], "name": m.get("name") or m["id"], "owned_by": m.get("owned_by", "")})
    return out


class OpenAIChat(Adapter):
    """Совместимый с OpenAI Chat Completions (OpenAI и поставщики с тем же интерфейсом: Z.ai, DeepSeek,
    OpenRouter, Mistral, локальные серверы — по их документации)."""
    ID = "openai-chat"
    NAME = "Совместимый с OpenAI (Chat Completions)"
    DEFAULT_URL = "https://api.openai.com/v1"

    def list_models(self, profile, key, cancel=None, max_pages: int = 20):
        return _openai_list(self, profile, key, cancel)

    @staticmethod
    def messages(system, messages):
        out = [{"role": "system", "content": system}] if system else []
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                msg = {"role": "assistant", "content": m.get("text") or None}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                          "function": {"name": c["name"],
                                                       "arguments": json.dumps(c["arguments"], ensure_ascii=False)}}
                                         for c in m["tool_calls"]]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        return out

    def body(self, profile, system, messages, tools):
        body = {"model": profile.model, "messages": self.messages(system, messages), "stream": True,
                "stream_options": {"include_usage": True}}
        host = urllib.parse.urlsplit(profile.base_url).hostname or ""
        token_param = "max_completion_tokens" if host.endswith("openai.com") else "max_tokens"
        if profile.max_output_tokens:
            body[token_param] = int(profile.max_output_tokens)
        if profile.temperature is not None:
            body["temperature"] = float(profile.temperature)
        if profile.reasoning and host.endswith("openai.com"):
            body["reasoning_effort"] = profile.reasoning
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                               "parameters": t["parameters"]}} for t in tools]
        return body

    def stream(self, profile, key, system, messages, tools, cancel=None):
        resp = self._request("POST", profile, key, "chat/completions", cancel=cancel, model=profile.model,
                             body=self.body(profile, system, messages, tools), accept="text/event-stream")
        calls, finish = {}, None
        for _event, data in self._events(resp):
            if data.strip() == "[DONE]":
                break
            chunk = _loads(data)
            if isinstance(chunk, dict) and chunk.get("error"):
                raise ApiError("server", _error_text(chunk) or "ошибка в потоке")
            if not isinstance(chunk, dict):
                continue
            if chunk.get("model"):
                yield "model", chunk["model"]
            if isinstance(chunk.get("usage"), dict):
                u = chunk["usage"]
                yield "usage", {"input_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens")}
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    yield "text", delta["content"]
                for tc in delta.get("tool_calls") or []:
                    c = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                    c["id"] = tc.get("id") or c["id"]
                    fn = tc.get("function") or {}
                    c["name"] = fn.get("name") or c["name"]
                    c["arguments"] += fn.get("arguments") or ""
                if choice.get("finish_reason"):
                    finish = choice["finish_reason"]
        for idx in sorted(calls):
            c = calls[idx]
            yield "tool_call", {"id": c["id"] or f"call_{idx}", "name": c["name"], "arguments": _args(c["arguments"])}
        yield "stop", finish or "stop"


class OpenAIResponses(Adapter):
    """OpenAI Responses API (официальный интерфейс OpenAI). Ответы не сохраняются у поставщика
    (``store: false``); элементы рассуждения передаются обратно в зашифрованном виде."""
    ID = "openai-responses"
    NAME = "OpenAI Responses API"
    DEFAULT_URL = "https://api.openai.com/v1"
    REASONING = True

    def list_models(self, profile, key, cancel=None, max_pages: int = 20):
        return _openai_list(self, profile, key, cancel)

    def body(self, profile, system, messages, tools):
        items = []
        for m in messages:
            if m["role"] == "user":
                items.append({"role": "user", "content": [{"type": "input_text", "text": m["text"]}]})
            elif m["role"] == "assistant":
                raw = (m.get("raw") or {}).get(self.ID)
                if raw:
                    items.extend(raw)
                    continue
                if m.get("text"):
                    items.append({"role": "assistant", "content": m["text"]})
                for c in m.get("tool_calls") or []:
                    items.append({"type": "function_call", "call_id": c["id"], "name": c["name"],
                                  "arguments": json.dumps(c["arguments"], ensure_ascii=False)})
            elif m["role"] == "tool":
                items.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": m["content"]})
        body = {"model": profile.model, "input": items, "stream": True, "store": False,
                "include": ["reasoning.encrypted_content"]}
        if system:
            body["instructions"] = system
        if profile.max_output_tokens:
            body["max_output_tokens"] = max(16, int(profile.max_output_tokens))
        if profile.temperature is not None:
            body["temperature"] = float(profile.temperature)
        if profile.reasoning:
            body["reasoning"] = {"effort": profile.reasoning}
        if tools:
            body["tools"] = [{"type": "function", "name": t["name"], "description": t["description"],
                              "parameters": t["parameters"]} for t in tools]
        return body

    def stream(self, profile, key, system, messages, tools, cancel=None):
        resp = self._request("POST", profile, key, "responses", cancel=cancel, model=profile.model,
                             body=self.body(profile, system, messages, tools), accept="text/event-stream")
        raw, calls, done = [], [], False
        for event, data in self._events(resp):
            ev = _loads(data)
            kind = event or (ev.get("type") if isinstance(ev, dict) else "")
            if not isinstance(ev, dict):
                continue
            if kind == "response.output_text.delta":
                yield "text", ev.get("delta") or ""
            elif kind == "response.output_item.done":
                item = ev.get("item") or {}
                raw.append(item)
                if item.get("type") == "function_call":
                    calls.append({"id": item.get("call_id") or item.get("id") or "", "name": item.get("name", ""),
                                  "arguments": _args(item.get("arguments"))})
            elif kind in ("response.completed", "response.incomplete"):
                r = ev.get("response") or {}
                if r.get("model"):
                    yield "model", r["model"]
                u = r.get("usage") or {}
                yield "usage", {"input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens")}
                reason = "stop" if kind == "response.completed" else \
                    ((r.get("incomplete_details") or {}).get("reason") or "incomplete")
                done = True
                for c in calls:
                    yield "tool_call", c
                yield "raw", {self.ID: raw}
                yield "stop", reason
            elif kind == "response.failed":
                r = ev.get("response") or {}
                raise ApiError("server", _error_text(r) or "ответ не получен (response.failed)")
            elif kind == "error":
                raise ApiError("server", str(ev.get("message") or _error_text(ev) or "ошибка в потоке")[:500])
        if not done:
            raise ApiError("malformed", "поток закончился без response.completed")


# ---------------------------------------------------------------------- Anthropic Messages
class AnthropicMessages(Adapter):
    """Anthropic Messages API. Версия API — в профиле (по умолчанию 2026-10-21, в которой параметр
    temperature убран: он передаётся только для более ранних версий)."""
    ID = "anthropic-messages"
    NAME = "Anthropic Messages API"
    DEFAULT_URL = "https://api.anthropic.com/v1"
    DEFAULT_AUTH = "x-api-key"
    DEFAULT_VERSION = "2026-10-21"
    REASONING = True

    def headers(self, profile, key):
        h = super().headers(profile, key)
        h["anthropic-version"] = profile.api_version or self.DEFAULT_VERSION
        return h

    def list_models(self, profile, key, cancel=None, max_pages: int = 20):
        out, after = [], None
        for _ in range(max_pages):
            query = {"limit": 100, **({"after_id": after} if after else {})}
            try:
                data = self._get_json(profile, key, "models", query=query, cancel=cancel)
            except ApiError as e:
                if e.status in (404, 405, 501):
                    raise ListingUnsupported() from None
                raise
            for m in data.get("data") or []:
                if isinstance(m, dict) and isinstance(m.get("id"), str):
                    out.append({"id": m["id"], "name": m.get("display_name") or m["id"]})
            if not data.get("has_more") or not data.get("last_id"):
                break
            after = data["last_id"]
        return out

    def body(self, profile, system, messages, tools):
        msgs = []
        for m in messages:
            if m["role"] == "user":
                msgs.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                raw = (m.get("raw") or {}).get(self.ID)
                if raw:
                    msgs.append({"role": "assistant", "content": raw})
                    continue
                blocks = [{"type": "text", "text": m["text"]}] if m.get("text") else []
                blocks += [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["arguments"]}
                           for c in m.get("tool_calls") or []]
                msgs.append({"role": "assistant", "content": blocks})
            elif m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                if m.get("is_error"):
                    block["is_error"] = True
                if msgs and msgs[-1]["role"] == "user" and isinstance(msgs[-1]["content"], list):
                    msgs[-1]["content"].append(block)
                else:
                    msgs.append({"role": "user", "content": [block]})
        body = {"model": profile.model, "max_tokens": int(profile.max_output_tokens or 4096), "messages": msgs,
                "stream": True}
        if system:
            body["system"] = system
        version = profile.api_version or self.DEFAULT_VERSION
        if profile.temperature is not None and version < "2026-10-21":
            body["temperature"] = float(profile.temperature)
        if profile.reasoning:
            body["thinking"] = {"type": "adaptive"}
            body["output_config"] = {"effort": profile.reasoning}
        if tools:
            body["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                             for t in tools]
        return body

    def stream(self, profile, key, system, messages, tools, cancel=None):
        resp = self._request("POST", profile, key, "messages", cancel=cancel, model=profile.model,
                             body=self.body(profile, system, messages, tools), accept="text/event-stream")
        blocks, partial, usage, stop, done = {}, {}, {}, None, False
        for event, data in self._events(resp):
            ev = _loads(data)
            if not isinstance(ev, dict):
                continue
            kind = ev.get("type") or event
            if kind == "message_start":
                msg = ev.get("message") or {}
                if msg.get("model"):
                    yield "model", msg["model"]
                usage["input_tokens"] = (msg.get("usage") or {}).get("input_tokens")
            elif kind == "content_block_start":
                blocks[ev.get("index", 0)] = dict(ev.get("content_block") or {})
            elif kind == "content_block_delta":
                idx, delta = ev.get("index", 0), ev.get("delta") or {}
                block = blocks.setdefault(idx, {"type": "text", "text": ""})
                dt = delta.get("type")
                if dt == "text_delta":
                    block["text"] = block.get("text", "") + delta.get("text", "")
                    yield "text", delta.get("text", "")
                elif dt == "input_json_delta":
                    partial[idx] = partial.get(idx, "") + delta.get("partial_json", "")
                elif dt == "thinking_delta":
                    block["thinking"] = block.get("thinking", "") + delta.get("thinking", "")
                elif dt == "signature_delta":
                    block["signature"] = block.get("signature", "") + delta.get("signature", "")
            elif kind == "content_block_stop":
                idx = ev.get("index", 0)
                block = blocks.get(idx) or {}
                if block.get("type") == "tool_use":
                    block["input"] = _args(partial.pop(idx, "")) if idx in partial else (block.get("input") or {})
            elif kind == "message_delta":
                stop = (ev.get("delta") or {}).get("stop_reason") or stop
                if (ev.get("usage") or {}).get("output_tokens") is not None:
                    usage["output_tokens"] = ev["usage"]["output_tokens"]     # накопительное значение
            elif kind == "message_stop":
                done = True
                break
            elif kind == "error":
                err = ev.get("error") or {}
                code = "rate_limit" if err.get("type") == "rate_limit_error" else "server"
                raise ApiError(code, f"{err.get('type', 'error')}: {err.get('message', '')}"[:500])
        if not done:
            raise ApiError("malformed", "поток закончился без message_stop")
        ordered = [blocks[i] for i in sorted(blocks)]
        for b in ordered:
            if b.get("type") == "tool_use":
                yield "tool_call", {"id": b.get("id", ""), "name": b.get("name", ""), "arguments": b.get("input") or {}}
        yield "usage", usage
        yield "raw", {self.ID: ordered}
        yield "stop", stop or "end_turn"


# ---------------------------------------------------------------------- Gemini
class Gemini(Adapter):
    """Gemini API (generateContent, поток — streamGenerateContent с alt=sse). Ключ — заголовок
    x-goog-api-key, а не параметр адреса."""
    ID = "gemini"
    NAME = "Google Gemini API"
    DEFAULT_URL = "https://generativelanguage.googleapis.com/v1beta"
    DEFAULT_AUTH = "x-goog-api-key"
    REASONING = True

    def list_models(self, profile, key, cancel=None, max_pages: int = 20):
        out, token = [], None
        for _ in range(max_pages):
            query = {"pageSize": 100, **({"pageToken": token} if token else {})}
            data = self._get_json(profile, key, "models", query=query, cancel=cancel)
            for m in data.get("models") or []:
                name = m.get("name") if isinstance(m, dict) else None
                if isinstance(name, str):
                    methods = m.get("supportedGenerationMethods") or m.get("supportedActions") or []
                    if methods and "generateContent" not in methods:
                        continue
                    out.append({"id": name.removeprefix("models/"), "name": m.get("displayName") or name})
            token = data.get("nextPageToken")
            if not token:
                break
        return out

    def body(self, profile, system, messages, tools):
        contents = []
        for m in messages:
            if m["role"] == "user":
                contents.append({"role": "user", "parts": [{"text": m["text"]}]})
            elif m["role"] == "assistant":
                raw = (m.get("raw") or {}).get(self.ID)
                if raw:
                    contents.append({"role": "model", "parts": raw})
                    continue
                parts = [{"text": m["text"]}] if m.get("text") else []
                parts += [{"functionCall": {"name": c["name"], "args": c["arguments"]}} for c in m.get("tool_calls") or []]
                contents.append({"role": "model", "parts": parts})
            elif m["role"] == "tool":
                part = {"functionResponse": {"name": m["name"], "response": {"result": m["content"]}}}
                tid = m.get("tool_call_id") or ""
                if tid and not tid.startswith("gem:"):          # свой номер DKP OS поставщику не передаётся
                    part["functionResponse"]["id"] = tid
                if contents and contents[-1]["role"] == "user" and "functionResponse" in contents[-1]["parts"][0]:
                    contents[-1]["parts"].append(part)
                else:
                    contents.append({"role": "user", "parts": [part]})
        body = {"contents": contents}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        cfg = {}
        if profile.temperature is not None:
            cfg["temperature"] = float(profile.temperature)
        if profile.max_output_tokens:
            cfg["maxOutputTokens"] = int(profile.max_output_tokens)
        if profile.reasoning:
            cfg["thinkingConfig"] = {"thinkingLevel": profile.reasoning.upper()}
        if cfg:
            body["generationConfig"] = cfg
        if tools:
            body["tools"] = [{"functionDeclarations": [{"name": t["name"], "description": t["description"],
                                                        "parametersJsonSchema": t["parameters"]} for t in tools]}]
        return body

    def stream(self, profile, key, system, messages, tools, cancel=None):
        model = urllib.parse.quote(profile.model, safe="-._~/")
        resp = self._request("POST", profile, key, f"models/{model}:streamGenerateContent", query={"alt": "sse"},
                             cancel=cancel, model=profile.model, body=self.body(profile, system, messages, tools),
                             accept="text/event-stream")
        parts, usage, finish, n = [], {}, None, 0
        for _event, data in self._events(resp):
            chunk = _loads(data)
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                raise ApiError("server", _error_text(chunk))
            if chunk.get("modelVersion"):
                yield "model", chunk["modelVersion"]
            um = chunk.get("usageMetadata") or {}
            if um:
                usage = {"input_tokens": um.get("promptTokenCount"), "output_tokens": um.get("candidatesTokenCount")}
            block = (chunk.get("promptFeedback") or {}).get("blockReason")
            if block:
                raise ApiError("bad_request", f"запрос заблокирован поставщиком: {block}")
            for cand in chunk.get("candidates") or []:
                for part in (cand.get("content") or {}).get("parts") or []:
                    parts.append(part)
                    if part.get("text") and not part.get("thought"):
                        yield "text", part["text"]
                    fc = part.get("functionCall")
                    if fc:
                        n += 1
                        yield "tool_call", {"id": fc.get("id") or f"gem:{n}", "name": fc.get("name", ""),
                                            "arguments": fc.get("args") or {}}
                finish = cand.get("finishReason") or finish
        yield "usage", usage
        yield "raw", {self.ID: parts}
        yield "stop", finish or "STOP"


ADAPTERS: dict[str, Adapter] = {}


def register_adapter(adapter: Adapter) -> Adapter:
    """Подключить адаптер протокола (без изменения интерфейса панели)."""
    if not adapter.ID or adapter.ID in ADAPTERS:
        raise ValueError(f"адаптер {adapter.ID!r} уже зарегистрирован или без идентификатора")
    ADAPTERS[adapter.ID] = adapter
    return adapter


for _a in (OpenAIResponses(), OpenAIChat(), AnthropicMessages(), Gemini()):
    register_adapter(_a)
