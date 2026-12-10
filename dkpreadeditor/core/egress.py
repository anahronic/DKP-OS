# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Исходящие HTTPS-запросы DKP OS к одобренной точке доступа (S-28 §3.2, D-090).

Используется адаптерами внешних моделей. Правила:

* адрес запроса — только в источнике (схема, хост, порт), который пользователь указал в профиле;
  учётные данные в адресе (``user:pass@``) и схемы, кроме ``https``, отклоняются;
* имя хоста разрешается один раз, соединение идёт на полученный адрес (подмена DNS между проверкой
  и подключением не помогает). Профиль удалённого поставщика не обращается к адресам компьютера,
  локальной и частной сети (loopback, link-local, частные диапазоны, общий адрес провайдера и т. п.);
  частная сеть и ``http`` допускаются только при явной политике профиля ``allow_private``;
* TLS проверяется всегда (системные корневые сертификаты, имя хоста, TLS 1.2+);
* перенаправления не выполняются: ответ 3xx — ошибка, ключ на другой адрес не уходит;
* объём ответа ограничен; отмена закрывает соединение из другого потока.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import ipaddress
import json
import select
import socket
import ssl
import threading
import time
import urllib.parse
from dataclasses import dataclass

MAX_JSON = 16 * 1024 * 1024
MAX_LINE = 4 * 1024 * 1024
USER_AGENT = "DKP-OS-models/1"       # без сведений о пользователе и его проекте


class EgressError(Exception):
    """Отказ или сбой исходящего запроса. ``code``: ``refused`` (правила DKP OS), ``redirect``, ``tls``,
    ``network``, ``timeout``, ``cancelled``, ``too_large``, ``malformed``."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class Endpoint:
    scheme: str
    host: str
    port: int
    allow_private: bool = False

    @property
    def origin(self) -> str:
        default = 443 if self.scheme == "https" else 80
        return f"{self.scheme}://{self.host}" + ("" if self.port == default else f":{self.port}")


def endpoint(url: str, allow_private: bool = False) -> Endpoint:
    """Проверить адрес точки доступа профиля и вернуть её источник."""
    try:
        p = urllib.parse.urlsplit((url or "").strip())
        port = p.port
    except ValueError as e:
        raise EgressError("refused", f"неверный адрес: {e}") from None
    if p.scheme not in ("https", "http") or not p.hostname:
        raise EgressError("refused", "адрес точки доступа — https://хост/путь")
    if p.username or p.password or "@" in p.netloc:
        raise EgressError("refused", "учётные данные в адресе не передаются: ключ хранится в хранилище секретов")
    if p.fragment:
        raise EgressError("refused", "адрес точки доступа без фрагмента (#…)")
    if p.scheme == "http" and not allow_private:
        raise EgressError("refused", "без шифрования (http) — только для локальной сети по явной политике профиля")
    host = p.hostname.lower().rstrip(".")
    return Endpoint(p.scheme, host, port or (443 if p.scheme == "https" else 80), allow_private)


def _same_origin(url: str, ep: Endpoint) -> urllib.parse.SplitResult:
    p = urllib.parse.urlsplit(url)
    host = (p.hostname or "").lower().rstrip(".")
    port = p.port or (443 if p.scheme == "https" else 80)
    if (p.scheme, host, port) != (ep.scheme, ep.host, ep.port) or p.username or p.password:
        raise EgressError("refused", f"запрос вне одобренного адреса {ep.origin}")
    return p


def _ip(addr: str):
    ip = ipaddress.ip_address(addr.split("%", 1)[0])
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip


def resolve(ep: Endpoint) -> list[str]:
    """Адреса хоста. Для удалённого профиля все адреса должны быть публичными: смесь публичного и
    частного адреса (приём подмены DNS) — отказ."""
    try:
        infos = socket.getaddrinfo(ep.host, ep.port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as e:
        raise EgressError("network", f"{ep.host}: имя не найдено ({e})") from None
    addrs = []
    for info in infos:
        addr = info[4][0]
        if addr not in addrs:
            addrs.append(addr)
    if not addrs:
        raise EgressError("network", f"{ep.host}: нет адресов")
    for addr in addrs:
        ip = _ip(addr)
        if ip.is_multicast or ip.is_unspecified:
            raise EgressError("refused", f"{ep.host}: недопустимый адрес {ip}")
        if not ep.allow_private and not ip.is_global:
            raise EgressError("refused", f"{ep.host} указывает на адрес компьютера или частной сети ({ip}); "
                                         "для локальных моделей включите в профиле «частная сеть»")
    return addrs


def tls_context(cafile: str | None = None) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=cafile)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


class Cancel:
    """Флаг отмены. Чтение ответа ждёт данных короткими интервалами и проверяет флаг, поэтому отмена из
    другого потока прерывает ожидание не позже чем через ``POLL`` секунд (в том числе в Windows, где
    закрытие сокета не прерывает уже начатый ``recv``)."""

    def __init__(self):
        self._lock = threading.Lock()
        self.cancelled = False
        self._sock = None

    def attach(self, sock):
        with self._lock:
            self._sock = sock

    def cancel(self):
        with self._lock:
            self.cancelled = True
            sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


POLL = 0.2


class _Reader:
    """Буферизованное чтение сокета с отменой и таймаутом бездействия."""

    def __init__(self, sock, cancel: Cancel | None, timeout: float):
        self.sock, self.cancel, self.timeout = sock, cancel, timeout
        self.buf = b""
        self.eof = False

    def _check(self):
        if self.cancel is not None and self.cancel.cancelled:
            raise EgressError("cancelled", "отменено")

    def fill(self) -> bool:
        """Дочитать данные; False — соединение закрыто."""
        if self.eof:
            return False
        deadline = time.monotonic() + self.timeout
        while True:
            self._check()
            pending = self.sock.pending() if isinstance(self.sock, ssl.SSLSocket) else 0
            if not pending:
                try:
                    ready, _, _ = select.select([self.sock], [], [], POLL)
                except (OSError, ValueError):
                    self._check()
                    raise EgressError("network", "соединение закрыто") from None
                if not ready:
                    if time.monotonic() > deadline:
                        raise EgressError("timeout", "превышено время ожидания ответа")
                    continue
            try:
                data = self.sock.recv(65536)
            except (ssl.SSLWantReadError, socket.timeout):
                continue
            except OSError as e:
                self._check()
                raise EgressError("network", f"ответ прерван: {e}") from None
            self._check()
            if not data:
                self.eof = True
                return False
            self.buf += data
            return True

    def readline(self, limit: int) -> bytes:
        while b"\n" not in self.buf:
            if len(self.buf) > limit:
                raise EgressError("too_large", "строка ответа слишком длинная")
            if not self.fill():
                line, self.buf = self.buf, b""
                return line
        line, _, self.buf = self.buf.partition(b"\n")
        if len(line) > limit:
            raise EgressError("too_large", "строка ответа слишком длинная")
        return line + b"\n"

    def read(self, n: int) -> bytes:
        while len(self.buf) < n:
            if not self.fill():
                break
        data, self.buf = self.buf[:n], self.buf[n:]
        return data

    def read_any(self) -> bytes:
        if not self.buf and not self.fill():
            return b""
        data, self.buf = self.buf, b""
        return data


class Response:
    def __init__(self, sock, reader: _Reader, status: int, headers: dict, cancel: Cancel | None):
        self.sock, self.reader, self.status, self.headers, self.cancel = sock, reader, status, headers, cancel

    def _body(self):
        """Тело ответа частями: Content-Length, chunked или до закрытия соединения."""
        r = self.reader
        if "chunked" in self.headers.get("transfer-encoding", "").lower():
            while True:
                size_line = r.readline(1024).strip().split(b";", 1)[0]
                if not size_line:
                    if r.eof:
                        raise EgressError("malformed", "поток chunked оборван")
                    continue
                try:
                    size = int(size_line, 16)
                except ValueError:
                    raise EgressError("malformed", "неверный размер части chunked") from None
                if size == 0:
                    return
                data = r.read(size)
                if len(data) < size:
                    raise EgressError("malformed", "поток chunked оборван")
                r.read(2)
                yield data
        elif "content-length" in self.headers:
            try:
                left = int(self.headers["content-length"])
            except ValueError:
                raise EgressError("malformed", "неверный Content-Length") from None
            while left > 0:
                data = r.read(min(left, 65536))
                if not data:
                    raise EgressError("malformed", "ответ короче Content-Length")
                left -= len(data)
                yield data
        else:
            while True:
                data = r.read_any()
                if not data:
                    return
                yield data

    def read_bytes(self, limit: int = MAX_JSON) -> bytes:
        out = bytearray()
        for part in self._body():
            out += part
            if len(out) > limit:
                raise EgressError("too_large", f"ответ больше {limit} байт")
        return bytes(out)

    def json(self, limit: int = MAX_JSON):
        data = self.read_bytes(limit)
        try:
            return json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise EgressError("malformed", "ответ не JSON") from None

    def lines(self):
        pending = b""
        for part in self._body():
            pending += part
            while b"\n" in pending:
                line, _, pending = pending.partition(b"\n")
                yield line
            if len(pending) > MAX_LINE:
                raise EgressError("too_large", "строка потока слишком длинная")
        if pending:
            yield pending

    def sse(self):
        """События ``text/event-stream``: пары (имя события или "", данные)."""
        event, data = "", []
        for raw in self.lines():
            text = raw.decode("utf-8", errors="replace").rstrip("\r")
            if not text:
                if data:
                    yield event, "\n".join(data)
                event, data = "", []
            elif text.startswith(":"):
                continue
            elif text.startswith("event:"):
                event = text[6:].strip()
            elif text.startswith("data:"):
                data.append(text[5:][1:] if text[5:].startswith(" ") else text[5:])
        if data:
            yield event, "\n".join(data)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def _connect(ep: Endpoint, addr: str, timeout: float, cafile):
    try:
        sock = socket.create_connection((addr, ep.port), timeout=min(timeout, 30.0))
    except socket.timeout:
        raise EgressError("timeout", f"{ep.host}: нет соединения") from None
    except OSError as e:
        raise EgressError("network", f"{ep.host}: {type(e).__name__}: {e}") from None
    if ep.scheme != "https":
        return sock
    try:
        return tls_context(cafile).wrap_socket(sock, server_hostname=ep.host)
    except ssl.SSLError as e:
        sock.close()
        raise EgressError("tls", f"{ep.host}: проверка TLS не пройдена ({e.reason or e})") from None
    except (OSError, socket.timeout) as e:
        sock.close()
        raise EgressError("network", f"{ep.host}: {type(e).__name__}: {e}") from None


def request(method: str, url: str, ep: Endpoint, *, headers=None, body=None, timeout: float = 60.0,
            cancel: Cancel | None = None, cafile: str | None = None) -> Response:
    """Запрос к одобренному источнику ``ep`` (HTTP/1.1, одно соединение на запрос). Ответ 3xx —
    ``EgressError("redirect")``: перенаправление не выполняется, ключ не уходит на другой адрес."""
    p = _same_origin(url, ep)
    if cancel is not None and cancel.cancelled:
        raise EgressError("cancelled", "отменено")
    addrs = resolve(ep)
    path = urllib.parse.urlunsplit(("", "", p.path or "/", p.query, ""))
    payload = b"" if body is None else (body if isinstance(body, bytes) else
                                        json.dumps(body, ensure_ascii=False).encode("utf-8"))
    host = ep.host if ":" not in ep.host else f"[{ep.host}]"
    default = 443 if ep.scheme == "https" else 80
    hdrs = {"Host": host if ep.port == default else f"{host}:{ep.port}", "User-Agent": USER_AGENT,
            "Accept-Encoding": "identity", "Connection": "close", **(headers or {})}
    if body is not None:
        hdrs.setdefault("Content-Type", "application/json")
        hdrs["Content-Length"] = str(len(payload))
    for k, v in hdrs.items():
        if any(c in str(k) + str(v) for c in "\r\n\x00"):
            raise EgressError("refused", "недопустимый символ в заголовке")
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
    sock = _connect(ep, addrs[0], timeout, cafile)
    if cancel is not None:
        cancel.attach(sock)
    try:
        sock.settimeout(POLL)
        sock.sendall(head.encode("utf-8") + payload)
        reader = _Reader(sock, cancel, timeout)
        status_line = reader.readline(8192).decode("iso-8859-1").strip()
        parts = status_line.split(" ", 2)
        if len(parts) < 2 or not parts[0].startswith("HTTP/") or not parts[1].isdigit():
            raise EgressError("malformed", "ответ не HTTP")
        status = int(parts[1])
        resp_headers = {}
        while True:
            line = reader.readline(65536).decode("iso-8859-1").strip()
            if not line:
                break
            k, _, v = line.partition(":")
            resp_headers[k.strip().lower()] = v.strip()
            if len(resp_headers) > 200:
                raise EgressError("malformed", "слишком много заголовков")
    except EgressError:
        sock.close()
        raise
    except (OSError, socket.timeout) as e:
        sock.close()
        if cancel is not None and cancel.cancelled:
            raise EgressError("cancelled", "отменено") from None
        raise EgressError("network", f"{ep.host}: {type(e).__name__}: {e}") from None
    if 300 <= status < 400:
        where = resp_headers.get("location", "")
        sock.close()
        try:
            target = urllib.parse.urlsplit(urllib.parse.urljoin(url, where))
            target_origin = f"{target.scheme}://{target.hostname or ''}"
        except ValueError:
            target_origin = "?"
        raise EgressError("redirect", f"{ep.origin} перенаправляет на {target_origin}: перенаправление не "
                                      "выполняется, ключ на другой адрес не передаётся")
    return Response(sock, reader, status, resp_headers, cancel)
