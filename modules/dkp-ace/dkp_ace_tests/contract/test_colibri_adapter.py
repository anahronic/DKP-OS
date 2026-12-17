# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контрактные тесты адаптера Colibri (DEV-002 §2).

Стаб-сервер реализует ДОКУМЕНТИРОВАННЫЙ API coli serve (docs/api.md
JustVugg/colibri, Apache-2.0): /health, /v1/chat/completions (SSE),
Bearer-аутентификация. Реальный запуск Colibri (большие MoE-модели GLM)
в среде разработки не требуется (§2); испытание на целевой машине —
docs/INSTALL_RU.md §6. Адаптер тестируется против контракта.
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dkp_ace.adapters.colibri import (ColibriProvider, ColibriServer,
                                      discover_models)
from dkp_ace.domain.errors import Error


CHAT_REPLY = (
    "data: {\"choices\": [{\"delta\": {\"content\": \"Анализ\"}}]}\n\n"
    "data: {\"choices\": [{\"delta\": {\"content\": \" готов.\"}}]}\n\n"
    "data: [DONE]\n\n"
)


class _StubColibriHandler(BaseHTTPRequestHandler):
    """Стаб по документации coli serve (loopback, Bearer)."""

    def log_message(self, *args):   # тихий лог
        pass

    def _auth_ok(self) -> bool:
        header = self.headers.get("Authorization", "")
        return header == f"Bearer {self.server.api_key}"

    def do_GET(self):
        if not self._auth_ok():
            self.send_response(401)
            self.end_headers()
            return
        if self.path == "/health":
            body = json.dumps({"status": "ok", "max_tokens": 4096,
                               "active": 1, "queued": 0,
                               "completed": 5, "rejected": 0}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/metrics":
            body = (b"# HELP first_output_seconds\n"
                    b"first_output_seconds_sum 0.25\n"
                    b"first_output_seconds_count 3\n"
                    b"engine_call_seconds_count 5\n")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if not self._auth_ok():
            self.send_response(401)
            self.end_headers()
            return
        if self.path == "/v1/chat/completions":
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length))
            if not payload.get("stream"):
                self.send_response(400)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for line in CHAT_REPLY.splitlines(keepends=True):
                self.wfile.write(line.encode())
                self.wfile.flush()
        else:
            self.send_response(404)
            self.end_headers()


class _FakeProc:
    """Двойник запущенного процесса coli serve (poll=None)."""

    pid = 424242

    @staticmethod
    def poll():
        return None


@pytest.fixture(scope="module")
def stub_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubColibriHandler)
    server.api_key = "stub-colibri-key"  # dkp-scan: allow — тестовое значение, не секрет
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()


class TestColibriServerFlags:
    """RAM/VRAM/SSD-конфигурации: фактические флаги запуска (§2)."""

    def _server(self, **kwargs) -> ColibriServer:
        return ColibriServer(
            "/nonexistent/coli", "/models/glm52", **kwargs)

    def test_argv_contains_tiering_flags(self):
        argv = self._server(ram_gb=16.0, vram_mb=8192, auto_tier=True,
                            gpu="cuda", ctx=8192,
                            models_dir="/nvme/models").build_argv()
        joined = " ".join(argv)
        for flag in ("serve", "--ram 16", "--vram 8192", "--auto-tier",
                     "--gpu cuda", "--ctx 8192", "--dir /nvme/models",
                     "--host 127.0.0.1"):
            assert flag in joined, flag

    def test_missing_launcher_refuses(self):
        server = self._server()
        with pytest.raises(Error) as err:
            server.start(max_wait_seconds=1.0)
        assert "Colibri launcher" in err.value.message


class TestColibriProviderAgainstStub:
    """Провайдер против стаба ДОКУМЕНТИРОВАННОГО API."""

    def _provider(self, stub_server) -> ColibriProvider:
        # подменяем transport на адрес стаба с его ключом; «запущенный»
        # процесс — двойник (poll=None => running)
        server = ColibriServer("/fake/coli", "/models/glm52",
                               port=stub_server.server_address[1])
        server.api_key = stub_server.api_key
        server._proc = _FakeProc()
        return ColibriProvider(server, model_name="glm-5.2-colibri")

    def test_health_and_capabilities(self, stub_server):
        provider = self._provider(stub_server)
        server = provider.server
        assert server.health_ok()
        assert server.running is True     # двойник процесса запущен
        caps = provider.capabilities()
        assert caps.available is True
        assert caps.engine_kind == "colibri_moe"
        assert "VRAM" in caps.note and "NVMe" in caps.note

    def test_streaming_generation(self, stub_server):
        provider = self._provider(stub_server)
        from dkp_ace.ports import GenerateRequest
        chunks = []
        result = provider.generate(
            GenerateRequest(prompt="Анализируй", max_tokens=20),
            on_chunk=chunks.append)
        assert result.text == "Анализ готов."
        assert result.tokens == 2
        assert any(c.text for c in chunks)
        assert result.finish_reason == "stop"

    def test_cancellation_by_stream_close(self, stub_server):
        provider = self._provider(stub_server)
        from dkp_ace.ports import GenerateRequest
        from dkp_ace.ports.host_services import CancelToken
        token = CancelToken()
        token.cancel()
        result = provider.generate(
            GenerateRequest(prompt="Длинный запрос", max_tokens=50),
            token=token)
        # закрытие потока освобождает слот движка (docs/api.md)
        assert result.finish_reason == "cancelled"

    def test_telemetry_from_health_and_metrics(self, stub_server):
        provider = self._provider(stub_server)
        telemetry = provider.server.telemetry()
        assert telemetry["health"]["status"] == "ok"
        assert telemetry["health"]["active"] == 1
        assert telemetry["metrics"]["first_output_seconds_count"] == 3.0

    def test_generation_requires_running_server(self):
        server = ColibriServer("/fake/coli", "/models/glm52")
        provider = ColibriProvider(server)
        from dkp_ace.ports import GenerateRequest
        with pytest.raises(Error):
            provider.generate(
                GenerateRequest(prompt="x", max_tokens=5))


class TestModelDiscovery:
    def test_discover_models(self, tmp_path):
        (tmp_path / "glm52_i4").mkdir()
        (tmp_path / "glm52_i4" / "model.safetensors").write_bytes(
            b"x" * (2 << 20))
        (tmp_path / "partial").mkdir()
        (tmp_path / "partial" / "notes.txt").write_text("частичная", encoding="utf-8")
        models = discover_models(str(tmp_path))
        by_name = {m["name"]: m for m in models}
        assert by_name["glm52_i4"]["status"] == "installed"
        assert by_name["glm52_i4"]["has_weights"] is True
        assert by_name["partial"]["status"] == "partial"

    def test_discover_empty_dir(self, tmp_path):
        assert discover_models(str(tmp_path)) == []
        assert discover_models("") == []
        assert discover_models("/no/such/dir") == []
