# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Интеграционные тесты песочницы (ТЗ §8): детекция бэкендов, валидация команд,
запрет сети, честная недоступность + ручной экспорт; ACE-адаптеры (ТЗ §6)."""
import pytest

import os
import socket
import sys

from dkp_ce.adapters.host_dkp_os import DkpOsSandbox
from dkp_ce.adapters.sandbox import (ManualFallbackSandbox, SandboxService, detect_sandbox_backends,
                                     validate_command, SandboxEscapeError)
from dkp_ce.adapters.ace import (ACEProviderRouter, HTTPACEProvider,
                                 ManualACEProvider, NullACEProvider)
from dkp_ce.domain import Error, DomainErrorCode
from dkp_ce.ports import ACEJobRequest, ACEJobType, SandboxRunRequest
from dkp_ce.ports import GitWorktree


def fake_worktree(tmp_path) -> GitWorktree:
    wt_dir = tmp_path / "wt"
    (wt_dir / "src").mkdir(parents=True)
    (wt_dir / "src" / "app.py").write_text("print('ok')\n", encoding="utf-8")
    return GitWorktree(worktree_id="wt", path=str(wt_dir), branch="ce/test",
                       base_commit="0" * 40)


class TestCommandValidation:
    def test_shell_injection_blocked(self):
        for evil in ("rm -rf /", "ls; cat /etc/passwd", "x && y", "x | y",
                     "cat `which sh`", "x > /tmp/pwned", "x $(id)",
                     "x\ny", "x\x00y", "export PATH=.", "../bin/sh", "/bin/sh"):
            with pytest.raises((SandboxEscapeError, Error)):
                validate_command(evil)

    def test_benign_commands_allowed(self):
        assert validate_command("python -m pytest -q")
        assert validate_command("python -m pytest tests/test_x.py -q")


class TestSandboxDetection:
    def test_detect_returns_list(self):
        backends = detect_sandbox_backends()
        assert isinstance(backends, list)

    def test_service_unavailable_reason_is_honest(self):
        service = SandboxService(backends=[])
        assert not service.available()
        assert service.unavailable_reason()
        assert "ручной экспорт" in service.unavailable_reason()

    def test_fallback_run_returns_unavailable(self, tmp_path):
        request = SandboxRunRequest(worktree=fake_worktree(tmp_path),
                                    commands=["python -m pytest -q"])
        result = ManualFallbackSandbox().run(request)
        assert result.status == "unavailable"

    def test_network_always_denied(self, tmp_path):
        """DKP OS: сеть для недоверенного вклада не разрешается ни при каком запросе."""
        request = SandboxRunRequest(worktree=fake_worktree(tmp_path),
                                    commands=["python -m pytest"],
                                    network_denied=False)
        with pytest.raises(Error) as err:
            DkpOsSandbox(None).run(request)
        assert err.value.code == DomainErrorCode.INVALID_SCHEMA

    def test_commands_validated_before_any_run(self, tmp_path):
        request = SandboxRunRequest(worktree=fake_worktree(tmp_path), commands=["python -c x; rm -rf /"])
        with pytest.raises((SandboxEscapeError, Error)):
            DkpOsSandbox(None).run(request)

    def test_without_dkp_os_sandbox_execution_is_disabled_honestly(self, tmp_path):
        backend = DkpOsSandbox(None)
        assert not backend.available() and "sandbox.run:isolated" in backend.unavailable_reason()
        request = SandboxRunRequest(worktree=fake_worktree(tmp_path), commands=["python -m pytest -q"])
        assert backend.run(request).status == "unavailable"


class TestDkpOsSandbox:
    """Вклады CE исполняются в изолированной среде DKP OS (CE-F01…F04, F09 устранены): сеть до хоста не
    проходит, файлы пользователя недоступны, оригинал рабочей копии не меняется, время ограничено."""

    @pytest.fixture
    def port(self, tmp_path):
        from dkp_ce.adapters.host_dkp_os import standalone_sandbox_port
        port = standalone_sandbox_port(str(tmp_path / "profile"))
        if not port.levels().get("isolated"):
            if "isolated" in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
                pytest.fail("изолированная среда DKP OS обязательна в этом окружении")
            pytest.skip("PLATFORM: изолированная среда DKP OS недоступна на этой машине")
        return port

    def test_contribution_runs_isolated(self, tmp_path, port):
        profile = tmp_path / "profile"
        wt_dir = profile / "wt"
        wt_dir.mkdir(parents=True)
        private = tmp_path / "private"
        private.mkdir()
        (private / "id_rsa").write_text("PRIVATE", encoding="utf-8")
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(2)
        (wt_dir / "check.py").write_text(
            "import socket, sys\n"
            "s = socket.socket(); s.settimeout(3)\n"
            "try:\n    s.connect(('127.0.0.1', %d)); print('NET')\nexcept Exception:\n    print('no-net')\n"
            "try:\n    open(r'%s').read(); print('READ')\nexcept Exception:\n    print('no-read')\n"
            "open('check.py', 'a').write('# changed')\n" % (srv.getsockname()[1], private / "id_rsa"),
            encoding="utf-8")
        before = (wt_dir / "check.py").read_text(encoding="utf-8")
        worktree = GitWorktree(worktree_id="wt", path=str(wt_dir), branch="ce/test", base_commit="0" * 40)
        try:
            result = DkpOsSandbox(port).run(SandboxRunRequest(worktree=worktree, commands=["python check.py"],
                                                              budget_wall_seconds=60))
        finally:
            srv.close()
        assert result.status == "completed", result.stderr_tail
        assert "no-net" in result.stdout_tail and "no-read" in result.stdout_tail
        assert "NET" not in result.stdout_tail.replace("no-net", "")
        assert (wt_dir / "check.py").read_text(encoding="utf-8") == before        # оригинал не изменён
        assert result.backend.startswith("dkp-os:") and result.report["level"] == "isolated"

    def test_wall_budget_stops_the_run(self, tmp_path, port):
        wt_dir = tmp_path / "profile" / "wt2"
        wt_dir.mkdir(parents=True)
        (wt_dir / "slow.py").write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
        worktree = GitWorktree(worktree_id="wt2", path=str(wt_dir), branch="ce/t", base_commit="0" * 40)
        result = DkpOsSandbox(port).run(SandboxRunRequest(worktree=worktree, commands=["python slow.py"],
                                                          budget_wall_seconds=3))
        assert result.status == "timeout"


class TestACEProviders:
    def test_null_provider_is_honest(self):
        provider = NullACEProvider()
        caps = provider.capabilities()
        assert caps["available"] is False and caps["job_types"] == []
        with pytest.raises(Error) as err:
            provider.submit(ACEJobRequest(job_type=ACEJobType.DRAFT_SPEC,
                                          payload={}))
        assert err.value.code == DomainErrorCode.ACE_UNAVAILABLE

    def test_manual_provider_flow(self):
        provider = ManualACEProvider()
        assert provider.capabilities()["available"]
        job_id = provider.submit(ACEJobRequest(job_type=ACEJobType.DRAFT_SPEC,
                                                payload={"idea": "x"}))
        assert provider.status(job_id).status == "pending"
        provider.complete_manually(job_id, [{"kind": "spec", "content": "{}"}])
        result = provider.result(job_id)
        assert result.status == "completed"
        assert result.provenance["deterministic"] is True
        assert "человеком" in result.provenance["note"]

    def test_manual_cancel(self):
        provider = ManualACEProvider()
        job_id = provider.submit(ACEJobRequest(job_type=ACEJobType.EXPLAIN,
                                                payload={}))
        assert provider.cancel(job_id)
        with pytest.raises(Error):
            provider.complete_manually(job_id, [])

    def test_job_validation(self):
        provider = ManualACEProvider()
        with pytest.raises(Error):
            provider.submit(ACEJobRequest(job_type="hack_the_planet", payload={}))
        with pytest.raises(Error):
            provider.submit(ACEJobRequest(job_type=ACEJobType.EXPLAIN, payload={},
                                           expiry_seconds=0))
        # сеть без явного инструмента запрещена
        with pytest.raises(Error):
            provider.submit(ACEJobRequest(job_type=ACEJobType.EXPLAIN, payload={},
                                           network=True))

    def test_router_prefers_http_then_manual_else_null(self):
        router_null = ACEProviderRouter()
        assert router_null.active_provider_name == "null"
        router_manual = ACEProviderRouter(manual_provider=ManualACEProvider())
        router_manual.capabilities()
        assert router_manual.active_provider_name == "manual"
        http = HTTPACEProvider("http://localhost:9")
        router_http = ACEProviderRouter(http_provider=http)
        router_http.capabilities()
        assert router_http.active_provider_name == "http"

    def test_http_requires_url(self):
        with pytest.raises(Error):
            HTTPACEProvider("")

    def test_http_unavailable_is_honest(self):
        http = HTTPACEProvider("http://localhost:9/dkp-ace")
        caps = http.capabilities()
        assert caps["available"] is False
        with pytest.raises(Error) as err:
            http.submit(ACEJobRequest(job_type=ACEJobType.EXPLAIN, payload={}))
        assert err.value.code == DomainErrorCode.ACE_UNAVAILABLE
