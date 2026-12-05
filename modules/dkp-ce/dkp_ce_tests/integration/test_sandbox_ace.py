# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Интеграционные тесты песочницы (ТЗ §8): детекция бэкендов, валидация команд,
запрет сети, честная недоступность + ручной экспорт; ACE-адаптеры (ТЗ §6)."""
import pytest

from dkp_ce.adapters.sandbox import (BwrapSandbox, ContainerSandbox,
                                     ManualFallbackSandbox, SandboxService,
                                     UnshareNetSandbox, detect_sandbox_backends,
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
        request = SandboxRunRequest(worktree=fake_worktree(tmp_path),
                                    commands=["python -m pytest"],
                                    network_denied=False)
        for backend in (ContainerSandbox("docker"), BwrapSandbox(),
                        UnshareNetSandbox()):
            with pytest.raises(Error) as err:
                backend.run(request)
            assert err.value.code == DomainErrorCode.INVALID_SCHEMA


@pytest.mark.slow
class TestUnshareBackend:
    """Если unshare доступен — реальный изолированный прогон; иначе PLATFORM skip."""

    def test_network_denied_for_real(self, tmp_path):
        backend = UnshareNetSandbox()
        if not backend.available():
            pytest.skip("PLATFORM: unshare -rn недоступен (нет user namespaces)")
        # сетевая попытка оформлена файлом: команды без shell-метасимволов
        worktree = fake_worktree(tmp_path)
        net_script = ("import urllib.request, sys\n"
                      "try:\n"
                      "    urllib.request.urlopen('http://203.0.113.1/', timeout=3)\n"
                      "    sys.exit(0)\n"
                      "except Exception:\n"
                      "    sys.exit(3)\n")
        import pathlib
        pathlib.Path(worktree.path, "net_check.py").write_text(net_script,
                                                               encoding="utf-8")
        request = SandboxRunRequest(worktree=worktree,
                                    commands=["python net_check.py"],
                                    budget_wall_seconds=30)
        result = backend.run(request)
        # exit 3 = сеть недоступна (как и задумано); exit 0 = сеть есть (плохо)
        assert result.status in ("completed", "failed", "timeout")
        if result.exit_code == 0:
            pytest.fail("Сеть доступна внутри песочницы — изоляция нарушена")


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
