# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""ACE-P01: служебные процессы движков. В DKP OS процесс запускает хост через порт ``tasks`` (учёт, признак ИИ,
остановка снимает учёт); автономно — обычный дочерний процесс."""
import subprocess
import sys

from dkp_ace.adapters.colibri import ColibriServer
from dkp_ace.adapters.service_process import release, spawn

STUB_SERVER = "\n".join([
    "import sys",
    "from http.server import BaseHTTPRequestHandler, HTTPServer",
    "port = int(sys.argv[sys.argv.index('--port') + 1])",
    "class H(BaseHTTPRequestHandler):",
    "    def do_GET(self):",
    "        self.send_response(200)",
    "        self.end_headers()",
    "        self.wfile.write(b'{}')",
    "    def log_message(self, *a):",
    "        pass",
    "HTTPServer(('127.0.0.1', port), H).serve_forever()", ""])


class FakeManaged:
    def __init__(self, popen):
        self.popen, self.closed = popen, 0

    def close(self):
        self.closed += 1


class FakePort:
    """Порт tasks хоста: запоминает запуск, процесс — обычный дочерний."""

    def __init__(self):
        self.calls, self.managed = [], []

    def start_process(self, argv, *, title="", ai=False, env=None, stdout=None, stderr=None):
        self.calls.append({"argv": argv, "title": title, "ai": ai, "env": env})
        m = FakeManaged(subprocess.Popen(argv, stdout=stdout, stderr=stderr, env=env))
        self.managed.append(m)
        return m


def test_spawn_goes_through_host_port_when_given():
    port = FakePort()
    popen, managed = spawn([sys.executable, "-c", "pass"], process_port=port, title="t")
    assert popen.wait(30) == 0 and managed is port.managed[0]
    assert port.calls[0]["ai"] is True and port.calls[0]["title"] == "t"
    release(managed)
    release(None)
    assert managed.closed == 1


def test_spawn_standalone_is_a_plain_child():
    popen, managed = spawn([sys.executable, "-c", "pass"])
    assert managed is None and popen.wait(30) == 0


def test_release_tolerates_host_errors():
    class Broken:
        def close(self):
            raise RuntimeError("хост недоступен")
    release(Broken())


def test_colibri_engine_process_through_host_port(tmp_path):
    stub = tmp_path / "stub.py"
    stub.write_text(STUB_SERVER, encoding="utf-8")

    class Stub(ColibriServer):
        def build_argv(self):
            return [sys.executable, str(stub), "--port", str(self.port)]
    port = FakePort()
    server = Stub(sys.executable, "", process_port=port)
    server.GRACEFUL_DEADLINE = 2.0
    assert server.start(max_wait_seconds=30)["status"] == "started"
    call = port.calls[0]
    assert call["title"] == "DKP-ACE: Colibri" and call["ai"] is True
    assert call["env"]["COLI_API_KEY"] == server.api_key          # токен — только в окружении процесса
    assert server.stop()["status"] == "stopped"
    assert port.managed[0].closed == 1 and port.managed[0].popen.poll() is not None
