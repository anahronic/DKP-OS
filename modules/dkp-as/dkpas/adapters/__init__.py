# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Adapters — standalone and (future) embedded DKP-OS adapters.

The standalone adapter wires the local HostServices (host/services.py) and
the offline/null device port. The embedded adapter is a contract-harness
stub only; it never installs into the real DKP-OS in this delivery.
"""
from typing import Optional


class StandaloneAdapter:
    """Wires DKP-AS for standalone execution (no host, no ACE)."""
    def __init__(self, workspace_root: str, data_dir: str, audit_log: str) -> None:
        from ..host import StandaloneHostServices, AudioAssistantPort
        self.host = StandaloneHostServices(workspace_root, data_dir, audit_log)
        self.ace = AudioAssistantPort(self.host)

    def negotiate(self, api_version: str) -> str:
        return self.host.negotiate_api(api_version)


class EmbeddedAdapter:
    """Contract-harness stub. NEVER instantiated against the real DKP-OS
    in this delivery (§3.2, §26). Used only by tests/contract_harness.py."""
    def __init__(self, host_services) -> None:
        self.host = host_services

    def install_into_host(self) -> None:
        raise NotImplementedError(
            "Embedded installation into DKP-OS is out of scope for this "
            "delivery (see HANDOFF.md and CLAUDE_PENDING_TASKS.md).")


__all__ = ["StandaloneAdapter", "EmbeddedAdapter"]
