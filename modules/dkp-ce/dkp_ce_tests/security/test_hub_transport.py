# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Транспорт клиента Hub (DKP OS: CE-F06, CE-F16, CE-F17, CE-F20): только HTTPS (HTTP — лишь loopback), токен не
уходит при перенаправлении на другой адрес, предел объёма ответа, повтор — только безопасных и идемпотентных
запросов, имя файла пакета навыка не берётся из ответа Hub."""
from __future__ import annotations

import http.server
import threading

import pytest

from dkp_ce.adapters import hub_http
from dkp_ce.adapters.hub_http import HubHTTPClient, check_hub_url
from dkp_ce.domain.errors import DomainErrorCode, Error


class Server:
    """Локальный HTTP-сервер: ``routes[path] = (status, headers, body)``; записывает запросы."""

    def __init__(self, routes):
        self.routes, self.seen = routes, []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def _serve(self):
                outer.seen.append((self.command, self.path, dict(self.headers)))
                status, headers, body = outer.routes.get(self.path.split("?")[0], (404, {}, b"{}"))
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                if "Content-Length" not in headers:
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _serve

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def servers():
    made = []

    def make(routes):
        s = Server(routes)
        made.append(s)
        return s
    yield make
    for s in made:
        s.close()


def test_https_only_except_loopback_and_no_credentials_in_url():
    for bad in ("http://hub.example.org", "ftp://hub.example.org", "https://user:pw@hub.example.org", "hub"):
        with pytest.raises(Error) as e:
            HubHTTPClient(bad)
        assert e.value.code == DomainErrorCode.INVALID_SCHEMA
    assert check_hub_url("https://hub.example.org/") == "https://hub.example.org"
    for ok in ("http://127.0.0.1:8080", "http://localhost:1", "http://[::1]:9"):
        assert HubHTTPClient(ok).base_url == ok


def test_token_is_not_sent_to_another_address_on_redirect(servers):
    other = servers({"/api/v1/health": (200, {}, b'{"status": "ok"}')})
    hub = servers({"/api/v1/health": (302, {"Location": other.url + "/api/v1/health"}, b""),
                   "/api/v1/version": (302, {"Location": "/api/v1/ok"}, b""),
                   "/api/v1/ok": (200, {}, b'{"status": "ok"}')})
    client = HubHTTPClient(hub.url, token="secret-token", max_retries=0)
    with pytest.raises(Error):
        client.health()
    assert other.seen == []                                          # чужой адрес не получил ни запроса, ни токена
    assert client.version() == {"status": "ok"}                      # тот же адрес — перенаправление допустимо
    assert hub.seen[-1][2].get("Authorization") == "Bearer secret-token"


def test_response_size_is_limited(servers, monkeypatch):
    monkeypatch.setattr(hub_http, "MAX_RESPONSE_BYTES", 64)
    monkeypatch.setattr(hub_http, "MAX_PACKAGE_BYTES", 64)
    big = b'{"x": "' + b"a" * 200 + b'"}'
    hub = servers({"/api/v1/health": (200, {}, big),
                   "/api/v1/version": (200, {"Content-Length": "100000"}, b"{}"),
                   "/api/v1/skills/s1/package": (200, {}, b"P" * 200)})
    client = HubHTTPClient(hub.url, max_retries=0)
    for call in (client.health, client.version, lambda: client.download_skill_package("s1")):
        with pytest.raises(Error) as e:
            call()
        assert "больше 64 байт" in e.value.message


def test_only_safe_or_idempotent_requests_are_retried(servers):
    hub = servers({"/api/v1/health": (503, {}, b"{}"), "/api/v1/auth/login": (503, {}, b"{}"),
                   "/api/v1/auth/register": (503, {}, b"{}")})
    client = HubHTTPClient(hub.url, max_retries=2, retry_base_delay=0)
    for call in (client.health, lambda: client.login("u", "p"), lambda: client.register("u", "p")):
        with pytest.raises(Error):
            call()
    counts = {p: sum(1 for _m, q, _h in hub.seen if q == p) for p in
              ("/api/v1/health", "/api/v1/auth/login", "/api/v1/auth/register")}
    assert counts == {"/api/v1/health": 3, "/api/v1/auth/login": 1, "/api/v1/auth/register": 3}


def test_skill_package_cache_name_is_not_taken_from_hub_id(tmp_path):
    from dkp_ce.application import Services
    from dkp_ce.application.context import build_context

    class FakeHub:
        def download_skill_package(self, skill_id):
            return b"PK-not-really-a-zip"
    ctx = build_context(profile_dir=str(tmp_path / "profile"))
    ctx.storage.settings.set("network_enabled", True)
    ctx.hub = FakeHub()
    svc = Services(ctx)
    for bad in ("../../escape", "a/b", "..", "x" * 300, ""):
        with pytest.raises(Error) as e:
            svc.skills.import_from_hub(bad)
        assert e.value.code == DomainErrorCode.INVALID_SCHEMA
    assert not (tmp_path / "escape.zip").exists() and not (tmp_path / "profile" / "escape.zip").exists()
    with pytest.raises(Error):                                       # не zip — отказ импорта, а не запись по id
        svc.skills.import_from_hub("skill-123")
    cached = list((tmp_path / "profile" / "hub_packages").glob("*.zip"))
    assert all(len(p.stem) == 64 for p in cached)                    # имя — хеш содержимого
