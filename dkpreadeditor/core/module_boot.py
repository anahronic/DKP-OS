# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Загрузчик модуля DKP OS в отдельном процессе песочницы (протокол ``dkp-module-rpc/1``, ``sandbox_service``).

Файл копируется в рабочую область сеанса и запускается **внутри песочницы**: только стандартная библиотека,
без импорта DKP OS. Запуск: ``python module_boot.py <каталог модуля> <модуль:функция>``.

Контракт модуля: функция входа ``entry(ctx)`` возвращает обработчик с методами

* ``commands() -> list[dict]`` — команды модуля: ``{"id", "title", "description"?, "params"? (JSON Schema
  объекта), "timeout"? (с), "category"?, "permissions"? (из ``read``, ``write``, ``net``; по умолчанию
  ``read``), "shared"? (``true`` — доступна агентам и другим подсистемам по их правам; иначе — только по
  действию пользователя)}``;
* ``call(method, params) -> результат JSON`` — исполнение команды (однопоточно, по очереди);
* ``shutdown()`` — необязательно, перед завершением.

``ctx``: ``module_id``, ``state_dir`` (постоянный каталог модуля, единственный доступный на запись вне
сеанса), ``emit(name, data)`` (событие модуля), ``log(text, level)``, ``cancelled()`` (DKP OS отменил текущий
запрос), ``request(method, params)`` — запрос к службе DKP OS (``net.fetch``: загрузка по HTTPS только с
адресов, одобренных пользователем в правах ``net.connect:<хост>``; отказ — ``HostError``). Исключение обработчика становится ошибкой ответа: атрибут ``code`` (строка) — код ошибки;
иначе ``PermissionError`` — ``permission_denied``, ``FileNotFoundError``/``KeyError`` — ``not_found``,
``ValueError``/``TypeError`` — ``invalid_params``, прочее — ``failed``.

Канал протокола — копия исходного stdout; сам stdout процесса перенаправлен в stderr, чтобы случайный
``print`` модуля не нарушал протокол (нарушение протокола DKP OS считает отказом модуля).
"""
import importlib
import io
import json
import os
import queue
import sys
import threading
import traceback

PROTOCOL = "dkp-module-rpc/1"
_ERRORS = ((PermissionError, "permission_denied"), (FileNotFoundError, "not_found"), (KeyError, "not_found"),
           (ValueError, "invalid_params"), (TypeError, "invalid_params"))


class HostError(Exception):
    """Отказ службы DKP OS на запрос модуля (``code`` — код ошибки контракта)."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Context:
    def __init__(self, out, module_id, state_dir):
        self.module_id, self.state_dir = module_id, state_dir
        self.granted = ()           # права модуля, одобренные пользователем (из ``dkp.hello``)
        self._out, self._lock = out, threading.Lock()
        self._current = None
        self._cancelled = set()
        self._waiting = {}
        self._ids = iter(range(1, 1 << 62))
        self._ids_lock = threading.Lock()
        self.closed = False

    def request(self, method, params=None, timeout=900.0):
        """Запрос к службе DKP OS (например, ``net.fetch``); ответ — ``result``, отказ — ``HostError``."""
        with self._ids_lock:
            rid = f"m{next(self._ids)}"
        slot = [threading.Event(), None]
        self._waiting[rid] = slot
        try:
            if self.closed:
                raise ConnectionError("канал DKP OS закрыт")
            self.send({"id": rid, "method": str(method), "params": params if params is not None else {}})
            if not slot[0].wait(timeout):
                raise TimeoutError(f"DKP OS не ответил на {method}")
        finally:
            self._waiting.pop(rid, None)
        msg = slot[1]
        if msg is None:
            raise ConnectionError("канал DKP OS закрыт")
        if "error" in msg:
            err = msg["error"] if isinstance(msg["error"], dict) else {}
            raise HostError(str(err.get("code") or "failed"), str(err.get("message") or ""))
        return msg.get("result")

    def send(self, msg):
        data = json.dumps(msg, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
        with self._lock:
            self._out.write(data.encode("utf-8"))
            self._out.flush()

    def emit(self, name, data=None):
        self.send({"method": "dkp.event", "params": {"name": str(name), "data": data if data is not None else {}}})

    def log(self, text, level="info"):
        self.send({"method": "dkp.log", "params": {"level": str(level), "text": str(text)[:4000]}})

    def cancelled(self):
        return self._current is not None and self._current in self._cancelled


def _error(e):
    code = getattr(e, "code", None)
    if not isinstance(code, str):
        code = next((c for t, c in _ERRORS if isinstance(e, t)), "failed")
    return {"code": code, "message": f"{type(e).__name__}: {e}"[:4000]}


def _reader(inp, q, ctx):
    for raw in inp:
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        if msg.get("method") == "$/cancel":
            ctx._cancelled.add((msg.get("params") or {}).get("id"))
            continue
        if "id" in msg and "method" in msg:
            q.put(msg)
        elif "id" in msg:                                     # ответ DKP OS на запрос модуля
            slot = ctx._waiting.get(msg["id"])
            if slot is not None:
                slot[1] = msg
                slot[0].set()
    ctx.closed = True
    for slot in list(ctx._waiting.values()):
        slot[0].set()
    q.put(None)


def serve(handler, ctx, inp):
    q = queue.Queue()
    threading.Thread(target=_reader, args=(inp, q, ctx), daemon=True).start()
    done = False
    while True:
        msg = q.get()
        if msg is None:
            break
        rid, method, params = msg["id"], msg.get("method"), msg.get("params") or {}
        ctx._current = rid
        try:
            if method == "dkp.hello":
                ctx.granted = tuple(str(p) for p in params.get("granted") or ())
                result = {"protocol": PROTOCOL, "module": ctx.module_id, "commands": list(handler.commands())}
            elif method == "dkp.shutdown":
                # сначала модуль завершает работу (запись, автосохранение), потом отвечает: DKP OS ждёт ответа и только
                # после него останавливает процесс (аудит DKP-DEV-011-R1-2, L1: ответ до завершения давал 5 с)
                done = True
                shutdown = getattr(handler, "shutdown", None)
                try:
                    if callable(shutdown):
                        shutdown()
                except Exception:   # noqa: BLE001 — ответ и выход всё равно
                    traceback.print_exc(limit=6, file=sys.stderr)
                ctx.send({"id": rid, "result": True})
                break
            else:
                result = handler.call(method, params)
            reply = {"id": rid, "result": result}
        except Exception as e:      # noqa: BLE001 — ошибка команды не завершает модуль
            traceback.print_exc(limit=6, file=sys.stderr)
            reply = {"id": rid, "error": _error(e)}
        finally:
            ctx._current = None
            ctx._cancelled.discard(rid)
        ctx.send(reply)
    shutdown = getattr(handler, "shutdown", None)
    if callable(shutdown) and not done:
        shutdown()


def main(argv):
    module_dir, entry = argv[1], argv[2]
    out = os.fdopen(os.dup(1), "wb", buffering=0)            # канал протокола
    os.dup2(2, 1)                                             # print модуля — в stderr
    sys.stdout = io.TextIOWrapper(os.fdopen(1, "wb", buffering=0), encoding="utf-8", errors="replace",
                                  write_through=True)
    inp = os.fdopen(os.dup(0), "rb", buffering=0)
    sys.stdin = io.TextIOWrapper(io.BytesIO(b""), encoding="utf-8")   # модуль не читает канал напрямую
    sys.path[:] = [p for p in sys.path if p not in ("", ".", os.path.dirname(os.path.abspath(__file__)))]
    sys.path.insert(0, module_dir)
    ctx = Context(out, os.environ.get("DKP_MODULE_ID", ""), os.environ.get("DKP_MODULE_STATE", ""))
    modname, _, func = entry.partition(":")
    try:
        handler = getattr(importlib.import_module(modname), func)(ctx)
    except Exception:               # noqa: BLE001
        traceback.print_exc(limit=8, file=sys.stderr)
        return 3
    serve(handler, ctx, io.BufferedReader(inp))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
