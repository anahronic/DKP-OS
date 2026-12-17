# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Интеграционный тест ACE ⇄ CE (ACE-R15; AT-11): реальный loopback HTTP.

Используется ФАКТИЧЕСКИЙ HTTPACEProvider из DKP-CE v0.2.0 (read-only;
DKP-CE не изменяется) — сильнейшее доказательство совместимости:
реальный клиент CE против реального сервера ACE через HTTP.
"""
import json
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("uvicorn")

# DKP-CE — соседняя рабочая копия модуля в DKP OS (modules/dkp-ce), только чтение
CE_SRC = Path(__file__).resolve().parents[3] / "dkp-ce"
if not (CE_SRC / "dkp_ce" / "adapters" / "ace.py").exists():
    pytest.skip("DKP-CE v0.2.0 недоступен для interop-теста",
                allow_module_level=True)
sys.path.insert(0, str(CE_SRC))

from dkp_ce.adapters.ace import HTTPACEProvider  # noqa: E402

from dkp_ace_tests.conftest import CORPUS_TEXTS  # noqa: E402


@pytest.fixture()
def live_server(trained_services):
    from dkp_ace.api.server import create_app
    import uvicorn
    app = create_app(trained_services, token="interop-token-1",  # dkp-scan: allow — тестовое значение, не секрет
                     bind_note=False)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = uvicorn.Config(app, host="127.0.0.1", port=port,
                             log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(60):
        try:
            with socket.create_connection(("127.0.0.1", port), 0.2):
                break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def _wait_terminal(provider, job_id, timeout=30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = provider.status(job_id)
        if status.status not in ("pending", "running"):
            return status
        time.sleep(0.2)
    return provider.status(job_id)


class TestCEInterop:
    """Реальный клиент CE (HTTPACEProvider) → реальный сервер ACE."""

    def test_capabilities_and_submit_and_result(self, trained_services,
                                                live_server):
        provider = HTTPACEProvider(live_server, token="interop-token-1",  # dkp-scan: allow — тестовое значение, не секрет
                                   timeout_seconds=10)
        caps = provider.capabilities()
        assert caps["available"] is True
        assert "dkp-ace" in caps["provider"]
        assert "explain" in caps["job_types"]

        # submit через реальный HTTP
        from dkp_ce.ports import ACEJobRequest
        request = ACEJobRequest(
            job_type="explain",
            payload={"text": "навык хранит"},
            allowed_workspace_paths=[],
            network=False, allowed_tools=[], expiry_seconds=60)
        job_id = provider.submit(request)
        status = _wait_terminal(provider, job_id)
        assert status.status == "completed", status.message

        result = provider.result(job_id)
        assert result.status == "completed"
        assert result.artifacts
        assert result.artifacts[0]["kind"] == "ace.explain"
        assert result.artifacts[0]["hash"]
        assert result.provenance["provider"] == "dkp-ace"
        assert "применение" in result.provenance.get("note", "")

    def test_all_seven_job_types_routed(self, trained_services, live_server):
        provider = HTTPACEProvider(live_server, token="interop-token-1",  # dkp-scan: allow — тестовое значение, не секрет
                                   timeout_seconds=10)
        from dkp_ce.ports import ACEJobRequest
        routed = []
        for job_type in ("draft_spec", "explain", "split_task",
                         "propose_patch", "propose_tests", "translate",
                         "candidate_skill"):
            request = ACEJobRequest(
                job_type=job_type,
                payload={"text": "память", "consent_ref": "c-1"
                         if job_type == "candidate_skill" else ""},
                allowed_workspace_paths=[], network=False,
                allowed_tools=[], expiry_seconds=60)
            job_id = provider.submit(request)
            status = _wait_terminal(provider, job_id)
            routed.append((job_type, status.status))
        by_type = dict(routed)
        # шесть маршрутизируются; candidate_skill с согласием — тоже
        for job_type in ("draft_spec", "explain", "split_task",
                         "propose_patch", "propose_tests", "translate",
                         "candidate_skill"):
            assert by_type[job_type] == "completed", \
                (job_type, by_type[job_type])

    def test_candidate_skill_without_consent_rejected(self,
                                                      trained_services,
                                                      live_server):
        provider = HTTPACEProvider(live_server, token="interop-token-1",  # dkp-scan: allow — тестовое значение, не секрет
                                   timeout_seconds=10)
        from dkp_ce.ports import ACEJobRequest
        request = ACEJobRequest(
            job_type="candidate_skill", payload={"text": "навык"},
            allowed_workspace_paths=[], network=False, allowed_tools=[],
            expiry_seconds=60)
        job_id = provider.submit(request)
        status = _wait_terminal(provider, job_id)
        assert status.status == "rejected"

    def test_cancel(self, trained_services, live_server):
        provider = HTTPACEProvider(live_server, token="interop-token-1",  # dkp-scan: allow — тестовое значение, не секрет
                                   timeout_seconds=10)
        from dkp_ce.ports import ACEJobRequest
        request = ACEJobRequest(
            job_type="explain", payload={"text": "длинный запрос"},
            allowed_workspace_paths=[], network=False, allowed_tools=[],
            expiry_seconds=60)
        job_id = provider.submit(request)
        provider.cancel(job_id)
        status = _wait_terminal(provider, job_id)
        assert status.status in ("completed", "cancelled")

    def test_unknown_job(self, trained_services, live_server):
        """Незнакомое задание — честная ошибка клиента CE."""
        provider = HTTPACEProvider(live_server, token="interop-token-1",  # dkp-scan: allow — тестовое значение, не секрет
                                   timeout_seconds=10)
        from dkp_ce.ports import ACEJobRequest
        from dkp_ce.domain.errors import Error
        with pytest.raises(Error):
            provider.submit(ACEJobRequest(
                job_type="hack_type", payload={"text": "x"},
                allowed_workspace_paths=[], network=False,
                allowed_tools=[], expiry_seconds=60))


class TestServerSecurity:
    def test_no_auth_rejected(self, trained_services, live_server):
        import urllib.request
        import urllib.error
        request = urllib.request.Request(
            live_server + "/capabilities", method="GET")
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(request, timeout=5)
        assert err.value.code == 401

    def test_wrong_token_rejected(self, trained_services, live_server):
        import urllib.request
        import urllib.error
        request = urllib.request.Request(live_server + "/capabilities")
        request.add_header("Authorization", "Bearer wrong")
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(request, timeout=5)
        assert err.value.code == 401

    def test_foreign_job_not_accessible(self, trained_services,
                                        live_server):
        import urllib.request
        import urllib.error
        request = urllib.request.Request(
            live_server + "/jobs/someone-else-job")
        request.add_header("Authorization", "Bearer interop-token-1")
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(request, timeout=5)
        assert err.value.code == 404

    def test_token_never_in_database(self, trained_services, live_server):
        import sqlite3
        db_path = str(Path(trained_services.ctx.profile_dir) / "ace" /
                      "ace.sqlite")
        conn = sqlite3.connect(db_path)
        try:
            raw = "".join(conn.iterdump()).encode("utf-8")
            assert b"interop-token-1" not in raw
        finally:
            conn.close()
