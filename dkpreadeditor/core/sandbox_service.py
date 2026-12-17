# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Длительный сеанс песочницы (S-25 §11, KL-042): процесс в песочнице живёт, пока нужен, и обменивается с
DKP OS сообщениями протокола ``dkp-module-rpc/1`` через stdin/stdout.

Протокол — JSON Lines (UTF-8, один объект JSON в строке, строка не длиннее ``max_frame`` байт):

* запрос DKP OS: ``{"id": <целое>, "method": "<имя>", "params": {...}}``;
* ответ процесса: ``{"id": <то же>, "result": ...}`` или ``{"id": ..., "error": {"code": "...",
  "message": "..."}}``;
* уведомление процесса (без ответа): ``{"method": "<имя>", "params": {...}}`` — в ``on_event``;
* запрос процесса к DKP OS: ``{"id": "<строка>", "method": "<имя>", "params": {...}}`` — в ``on_request``,
  ответ уходит процессу тем же видом; без обработчика — ошибка ``unavailable``;
* отмена запроса DKP OS: уведомление ``{"method": "$/cancel", "params": {"id": <id>}}``.

Нарушение протокола (не JSON, не объект, слишком длинная строка) завершает сеанс: недоверенный процесс не
может заставить DKP OS накапливать память или принимать мусор. stderr процесса — только хвост для
диагностики (секреты скрываются). Пределы ``Profile.limits`` действуют весь сеанс; ``wall_seconds`` — предел
времени жизни.
"""
from __future__ import annotations

import itertools
import json
import queue
import threading
import time
from typing import Any, Callable

from . import redaction
from .api import ERROR_CODES, ContractError

PROTOCOL = "dkp-module-rpc/1"
MAX_EVENTS = 1000           # очередь уведомлений и запросов процесса (дальше — противодавление на чтение)


class Channel:
    """Сборка сообщений из потока stdout: строки приходят частями и по нескольку."""

    def __init__(self, max_frame: int):
        self.max_frame = int(max_frame)
        self.buf = bytearray()
        self.on_message: Callable[[dict], None] | None = None
        self.eof = threading.Event()
        self.error = ""

    def feed(self, chunk: bytes):
        if not chunk:
            self.eof.set()
            return
        if self.error:
            return                  # сеанс уже завершается: поток дочитывается, данные не хранятся
        self.buf += chunk
        while not self.error:
            i = self.buf.find(b"\n")
            if i < 0:
                if len(self.buf) > self.max_frame:
                    self._violate(f"сообщение длиннее {self.max_frame} байт")
                return
            line = bytes(self.buf[:i])
            del self.buf[:i + 1]
            if len(line) > self.max_frame:
                self._violate(f"сообщение длиннее {self.max_frame} байт")
                return
            if not line.strip():
                continue
            try:
                msg = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._violate("строка вывода — не JSON")
                return
            if not isinstance(msg, dict):
                self._violate("сообщение — не объект JSON")
                return
            if self.on_message is not None:
                self.on_message(msg)

    def _violate(self, why: str):
        self.error = why
        self.buf = bytearray()


# коды ошибок команд, которые служба (модуль) может сообщить DKP OS сверх кодов контракта
COMMAND_LEVEL_CODES = frozenset({"context_unavailable", "budget_exceeded", "invalid_params", "permission_denied",
                                 "cancelled"})


def _remote_error(err) -> ContractError:
    if not isinstance(err, dict):
        return ContractError("failed", "служба вернула ошибку без описания")
    code = str(err.get("code") or "failed")
    message = redaction.scrub(str(err.get("message") or ""))[:4000]
    # код уровня команд DKP OS (модуль сообщает «контекст недоступен», «бюджет исчерпан») — в подробностях; код
    # контракта остаётся из словаря контракта (неизвестный — failed)
    # "remote": ошибку сообщил сам процесс в ответе — в отличие от тайм-аута, закрытого канала и т. п. на стороне DKP OS
    # (аудит DKP-DEV-011-R1-2, L5: иначе отказ DKP OS записывался в аудит как отказ модуля)
    details = {"remote": True, "command_code": code} if code in COMMAND_LEVEL_CODES else {"remote": True}
    return ContractError(code if code in ERROR_CODES else "failed", message, details)


class ServiceSession:
    """Сеанс, запущенный ``SandboxManager.start_service``. Потокобезопасен: ``call`` можно вызывать из
    нескольких потоков одновременно."""

    def __init__(self, manager, live, channel: Channel, on_event=None, on_request=None, on_exit=None):
        self.manager, self._live, self.channel = manager, live, channel
        s = live.session
        self.id, self.owner, self.level, self.backend = s.id, s.owner, s.level, s.backend
        self.on_event, self.on_request, self.on_exit = on_event, on_request, on_exit
        self.status, self.reason, self.exit_code = "running", "", None
        self._ids = itertools.count(1)
        self._pending: dict[int, list] = {}          # id -> [Event, ответ]
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._done = threading.Event()
        self._closing = False                        # сеанс завершается: новые вызовы не принимаются
        self._events: queue.Queue = queue.Queue(MAX_EVENTS)
        self._stderr = b""
        self._stop_reason = ""
        channel.on_message = self._on_message
        self._watcher = threading.Thread(target=self._watch, name=f"sandbox-service-{self.id}", daemon=True)
        self._dispatcher = threading.Thread(target=self._dispatch, name=f"sandbox-events-{self.id}", daemon=True)

    def _start(self):
        self._dispatcher.start()
        self._watcher.start()
        return self

    # ------------------------------------------------------------------ вызовы
    @property
    def alive(self) -> bool:
        return not self._closing

    def call(self, method: str, params: dict | None = None, timeout: float = 60.0, token=None) -> Any:
        """Запрос к процессу; ответ — ``result``. Ошибка процесса — ``ContractError`` с его кодом (неизвестный код —
        ``failed``); истёк ``timeout`` — ``unavailable``; отмена ``token`` — ``cancelled``; сеанс завершён —
        ``unavailable``."""
        if not isinstance(method, str) or not method:
            raise ContractError("invalid_params", "имя метода службы")
        rid = next(self._ids)
        slot = [threading.Event(), None]
        with self._lock:
            if self._closing:
                raise ContractError("unavailable", self._ended())
            self._pending[rid] = slot
        try:
            self._send({"id": rid, "method": method, "params": params if params is not None else {}})
            deadline = time.monotonic() + timeout
            while not slot[0].wait(0.05):
                if token is not None and getattr(token, "cancelled", False):
                    self._try_send({"method": "$/cancel", "params": {"id": rid}})
                    raise ContractError("cancelled", "запрос к службе отменён")
                if time.monotonic() >= deadline:
                    self._try_send({"method": "$/cancel", "params": {"id": rid}})
                    raise ContractError("unavailable", f"служба не ответила за {timeout:g} с")
        finally:
            with self._lock:
                self._pending.pop(rid, None)
        msg = slot[1]
        if msg is None:
            raise ContractError("unavailable", self._ended())
        if "error" in msg:
            raise _remote_error(msg["error"])
        return msg.get("result")

    def notify(self, method: str, params: dict | None = None):
        """Уведомление процессу (без ответа)."""
        self._send({"method": method, "params": params if params is not None else {}})

    def _send(self, msg: dict):
        data = (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if self._closing:
            raise ContractError("unavailable", self._ended())
        try:
            with self._write_lock:
                self._live.proc.write(data)
        except (OSError, ValueError, AttributeError):
            raise ContractError("unavailable", self._ended() if self._closing else
                                "канал службы закрыт") from None

    def _try_send(self, msg: dict):
        try:
            self._send(msg)
        except ContractError:
            pass

    def _ended(self) -> str:
        return f"служба завершилась: {self.status}" + (f" ({self.reason})" if self.reason else "")

    # ------------------------------------------------------------------ входящие сообщения
    def _on_message(self, msg: dict):
        if "method" in msg:
            if not isinstance(msg.get("method"), str):
                self.channel._violate("имя метода — не строка")
                return
            while True:                 # уведомления и запросы процесса — в отдельном потоке
                try:
                    self._events.put(msg, timeout=0.5)
                    return
                except queue.Full:
                    if self._done.is_set():
                        return
        rid = msg.get("id")
        with self._lock:
            slot = self._pending.get(rid) if isinstance(rid, int) else None
        if slot is not None:
            slot[1] = msg
            slot[0].set()

    def _dispatch(self):
        while True:
            try:
                msg = self._events.get(timeout=0.5)
            except queue.Empty:
                if self._done.is_set():
                    return
                continue
            if msg is None:
                return
            method, params = msg["method"], msg.get("params")
            params = params if isinstance(params, dict) else {}
            if "id" not in msg:
                if self.on_event is not None:
                    try:
                        self.on_event(method, params)
                    except Exception:     # noqa: BLE001 — обработчик хоста не роняет сеанс
                        pass
                continue
            rid = msg["id"]
            if self.on_request is None:
                reply = {"id": rid, "error": {"code": "unavailable", "message": f"метод хоста {method} недоступен"}}
            else:
                try:
                    reply = {"id": rid, "result": self.on_request(method, params)}
                except ContractError as e:
                    reply = {"id": rid, "error": {"code": e.code, "message": e.message}}
                except Exception as e:    # noqa: BLE001
                    reply = {"id": rid, "error": {"code": "failed", "message": f"{type(e).__name__}"}}
            self._try_send(reply)

    # ------------------------------------------------------------------ жизненный цикл
    def _watch(self):
        live = self._live
        proc, cancel = live.proc, live.cancel
        deadline = time.monotonic() + live.profile.limits.wall_seconds
        status, reason = "error", ""
        try:
            while proc.alive_tree():
                if cancel.is_set():
                    proc.kill_tree()
                    status, reason = "cancelled", self._stop_reason or "остановлено"
                    break
                if time.monotonic() >= deadline:
                    proc.kill_tree()
                    status, reason = "timeout", f"превышен предел времени {live.profile.limits.wall_seconds} с"
                    break
                if self.channel.error:
                    proc.kill_tree()
                    status, reason = "error", f"нарушение протокола {PROTOCOL}: {self.channel.error}"
                    break
                time.sleep(0.05)
            else:
                proc.finish(2.0)
                code = proc.poll()
                live.session.exit_code = self.exit_code = code
                if cancel.is_set():
                    status, reason = "cancelled", self._stop_reason or "остановлено"
                elif self.channel.error:
                    status, reason = "error", f"нарушение протокола {PROTOCOL}: {self.channel.error}"
                else:
                    status = "finished" if code == 0 else "failed"
        except Exception as e:      # noqa: BLE001
            status, reason = "error", f"{type(e).__name__}: {e}"
        finally:
            try:
                self._stderr = bytes(proc.err)
            except Exception:
                pass
            with self._lock:
                self.status, self.reason = status, reason
                self._closing = True
                pending = list(self._pending.values())
            for slot in pending:
                slot[0].set()               # ответа нет — вызов получит «служба завершилась»
            try:
                self.manager._close(live, status, reason)
            except Exception:
                pass
            self._done.set()                # после уборки: сеанс снят с учёта, права отозваны
            try:
                self._events.put_nowait(None)
            except queue.Full:
                pass                        # обработчик сам завершится по признаку окончания сеанса
            if self.on_exit is not None:
                try:
                    self.on_exit(status, reason)
                except Exception:           # noqa: BLE001 — обработчик хоста не мешает уборке
                    pass

    def stop(self, grace: float = 3.0, reason: str = "") -> str:
        """Завершить сеанс: закрыть stdin (процесс завершается сам) и через ``grace`` секунд — принудительно."""
        if not self._done.is_set():
            try:
                self._live.proc.close_stdin()
            except Exception:
                pass
            if not self._done.wait(grace):
                self._stop_reason = reason or "остановлено DKP OS"
                self._live.cancel.set()
                try:
                    self._live.proc.kill_tree()
                except Exception:
                    pass
        self._done.wait(10.0)
        return self.status

    def wait(self, timeout: float | None = None) -> str | None:
        return self.status if self._done.wait(timeout) else None

    def stderr_tail(self, limit: int = 8000) -> str:
        raw = self._stderr if self._done.is_set() else bytes(getattr(self._live.proc, "err", b""))
        return redaction.scrub(raw[-limit:].decode("utf-8", "replace"))

    def describe(self) -> dict:
        d = self._live.session.describe()
        d.update(service=True, protocol=PROTOCOL, alive=self.alive, status=self.status if not self.alive
                 else d.get("status"))
        return d
