# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Host contract harness tests — CT-AS-01..17 (AT-26)."""
import os
import pytest

from dkpas.host import (
    StandaloneHostServices, AudioAssistantPort, ContractError, IncompatibleService,
    MissingService, PermissionDenied, Grant, APIVersioningContract,
)
import tempfile


@pytest.fixture
def host(tmp_path):
    return StandaloneHostServices(
        workspace_root=str(tmp_path / "ws"),
        data_dir=str(tmp_path / "data"),
        audit_log=str(tmp_path / "audit.log"),
    )


class TestContracts:
    def test_all_17_present(self, host):
        # 17 contracts in the dict
        assert len(host.contracts) == 17

    def test_api_versioning_major_mismatch(self, host):
        with pytest.raises(IncompatibleService):
            host.api_versioning.negotiate("2.0.0")

    def test_api_versioning_ok(self, host):
        assert host.negotiate_api("1.0.0") == "1.0.0-draft"


class TestCommandRegistry:
    def test_duplicate_rejected(self, host):
        host.command_registry.register("audio.test", {}, lambda: None)
        with pytest.raises(ContractError):
            host.command_registry.register("audio.test", {}, lambda: None)

    def test_prefix_required(self, host):
        with pytest.raises(ContractError):
            host.command_registry.register("notaudio.x", {}, lambda: None)

    def test_invoke(self, host):
        host.command_registry.register("audio.ping", {}, lambda: "pong")
        assert host.command_registry.invoke("audio.ping", "caller", {}) == "pong"


class TestEventBus:
    def test_pcm_rejected(self, host):
        with pytest.raises(ContractError):
            host.event_bus.publish("audio.x", {"pcm": b"\x00" * 100})

    def test_subscribe_deliver(self, host):
        got = []
        host.event_bus.subscribe("audio.test", lambda ev: got.append(ev))
        host.event_bus.publish("audio.test", {"x": 1})
        assert len(got) == 1


class TestPermissions:
    def test_grant_revoke(self, host):
        host.permissions.grant("file:read", "/tmp/x")
        assert host.permissions.check("file:read", "/tmp/x")
        host.permissions.revoke("file:read", "/tmp/x")
        assert not host.permissions.check("file:read", "/tmp/x")

    def test_require_raises(self, host):
        with pytest.raises(PermissionDenied):
            host.permissions.require("mic:record", "/dev/snd")


class TestAgentManager:
    def test_shell_refused(self, host):
        with pytest.raises(PermissionDenied):
            host.agent_manager.request("x", {"shell": "rm -rf /"})

    def test_stop_all(self, host):
        host.agent_manager.stop_all()
        with pytest.raises(ContractError):
            host.agent_manager.request("x", {})


class TestSandbox:
    def test_untrusted_refused_without_os(self, host):
        # default sandbox level is "process" (not "os") -> untrusted exec refused
        from dkpas.host import PermissionDenied
        with pytest.raises((PermissionError, PermissionDenied)):
            host.sandbox.require_untrusted_exec()


class TestAudit:
    def test_refuses_sensitive(self, host):
        with pytest.raises(ContractError):
            host.audit.record("x", {"pcm": b"\x00"})

    def test_record_ok(self, host):
        sha = host.audit.record("action", {"k": "v"})
        assert len(sha) == 64


class TestStorage:
    def test_traversal_rejected(self, host):
        with pytest.raises(PermissionError):
            host.storage.write("../../etc/passwd", b"x")


class TestMemoryExchange:
    def test_refuses_user_material(self, host):
        with pytest.raises(PermissionDenied):
            host.memory.propose("x", {"user_audio": b"x"})


class TestACE:
    def test_unavailable_typed_error(self, host):
        ace = AudioAssistantPort(host)
        r = ace.analyze_selection(project_id="p", revision=1,
                                  selection={"region": "x"}, budget={},
                                  permission_scope="read")
        assert r["status"] == "error"
        assert r["error"] == "ACE_UNAVAILABLE"

    def test_refuses_external_payload(self, host):
        ace = AudioAssistantPort(host)
        ace.set_available(True)
        r = ace.propose_edit(project_id="p", revision=1,
                             selection={"pcm": b"\x00"}, budget={},
                             permission_scope="read")
        assert r["error"] == "REFUSED_PAYLOAD"
