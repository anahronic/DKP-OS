# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.ports.adapters — Ports & Adapters (ТЗ §20).

Ports: SimulationEngineAdapter, JusticeEngineAdapter, OracleAdapter,
AIProviderAdapter, ComputeEngineAdapter, IdentityAdapter, StorageAdapter,
AuditAdapter, DKPOSAdapter.

Integration honesty (ТЗ §20): DKP Court fully functions WITHOUT DKP-OS,
DKP-CE and DKP-ACE.  Where no tested implementation of an external
component is available, the adapter is explicitly INTEGRATION_PENDING —
never a hidden stub pretending to be an integration.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Protocol

from ..agents.llm_provider import AIProvider, RuleBasedProvider
from ..audit.report import AuditReportBuilder
from ..core.justice import ConsequenceVector, compute_justice
from ..corpus.store import CorpusStore
from ..court.simulation import CourtSimulator


class IntegrationStatus:
    ACTIVE = "ACTIVE"                    # implemented and used
    INTEGRATION_PENDING = "INTEGRATION_PENDING"  # external system not reachable
    NOT_APPLICABLE = "NOT_APPLICABLE"


@dataclass
class PortStatus:
    port: str
    implementation: str
    status: str
    detail: str = ""


class SimulationEngineAdapter(Protocol):
    def run_series(self, *a, **kw): ...


class DefaultSimulationAdapter:
    """Uses dkp_court's own simulator.  Reuse of the external
    dkp-l8-simulation-engine (github.com/anahronic/dkp-l8-simulation-engine)
    was audited: its core (deterministic RNG, oracle models, manifest
    provenance) is domain-specific to prevention-simulation; the concepts
    (deterministic seeding, provenance manifests) are reused here in
    design, not in code (different domain models, incompatible APIs).
    The adapter port remains the seam for future integration.
    """
    def __init__(self, simulator: Optional[CourtSimulator] = None):
        self.simulator = simulator or CourtSimulator()
        self.status = PortStatus(
            "SimulationEngineAdapter", "dkp_court.court.simulation",
            IntegrationStatus.ACTIVE,
            "external dkp-l8-simulation-engine audited (commit 8a7c861); "
            "concepts reused, no code dependency")

    def run_series(self, *a, **kw):
        return self.simulator.run_series(*a, **kw)


class JusticeEngineAdapter:
    """Deterministic DKP Justice kernel behind a port."""
    def __init__(self):
        self.status = PortStatus(
            "JusticeEngineAdapter", "dkp_court.core.justice",
            IntegrationStatus.ACTIVE,
            "DKP-1-IMPACT/IDENTITY/JUSTICE/AXIOMS@2026-10-04, "
            "edition hashes verified against canonical SHA256SUMS.txt")

    def compute(self, action_id, impact, responsibility, axioms, **kw) -> ConsequenceVector:
        return compute_justice(action_id, impact, responsibility, axioms, **kw)


class OracleAdapter:
    """DKP-0-ORACLE-001 Physical Truth Layer port.

    No live oracle exists in this deployment: every oracle-backed datum
    must come through the documented oracle interface; user evidence is
    NOT PTL data (ТЗ §10).  Status: INTEGRATION_PENDING.
    """
    def __init__(self):
        self.status = PortStatus(
            "OracleAdapter", "none",
            IntegrationStatus.INTEGRATION_PENDING,
            "no DKP Oracle endpoint available; PTL-verified inputs are "
            "impossible until integrated — the DKP Justice path reports "
            "this honestly rather than faking oracle data")

    def verify_measurement(self, datum: dict) -> dict:
        return {
            "oracle_status": "NOT_PTL_VERIFIED",
            "reason": "no oracle connected (INTEGRATION_PENDING); user "
                      "evidence is not Physical Truth Layer data",
            "consequence": "downstream systems must treat the datum as "
                           "unverified input, per DKP-0-ORACLE-001",
        }


class AIProviderAdapter:
    """Single interface for local and cloud models (ТЗ §30)."""
    def __init__(self, provider: Optional[AIProvider] = None):
        self.provider = provider or RuleBasedProvider()
        self.status = PortStatus(
            "AIProviderAdapter", type(self.provider).__name__,
            IntegrationStatus.ACTIVE,
            "local rule-based by default (offline mode, zero cost, "
            "deterministic); cloud providers can be attached by the "
            "operator under the case's privacy policy")

    def set_provider(self, provider: AIProvider) -> None:
        """Changing the provider changes PHRASING, never deterministic
        results (ТЗ §28: provider swap must not alter outcomes)."""
        self.provider = provider
        self.status = PortStatus(
            "AIProviderAdapter", type(provider).__name__,
            IntegrationStatus.ACTIVE, "provider swapped")


class ComputeEngineAdapter:
    """Abstracts where deterministic computations run (local vs external
    compute, e.g. a future DKP-CE)."""
    def __init__(self):
        self.status = PortStatus(
            "ComputeEngineAdapter", "local python stdlib",
            IntegrationStatus.ACTIVE,
            "deterministic kernel runs in-process with exact Decimal "
            "arithmetic; DKP-CE integration pending (no public API)")

    def execute(self, fn, *a, **kw):
        return fn(*a, **kw)


class IdentityAdapter:
    """Identity services port (DKP-1-IDENTITY semantic level)."""
    def __init__(self):
        self.status = PortStatus(
            "IdentityAdapter", "dkp_court.core.identity",
            IntegrationStatus.ACTIVE,
            "protocol-level attribution; no external identity service")

    def bind(self, *a, **kw):
        from ..core.identity import bind_responsibility
        return bind_responsibility(*a, **kw)


class StorageAdapter:
    """Storage port (ADR-0004)."""
    def __init__(self, store: CorpusStore):
        self.store = store
        self.status = PortStatus(
            "StorageAdapter", "SQLite + FTS5", IntegrationStatus.ACTIVE,
            "transactional local storage; PostgreSQL adapter can replace it "
            "behind this port")

    def get_store(self) -> CorpusStore:
        return self.store


class AuditAdapter:
    """Audit services port (DKP-8-AUDIT-001)."""
    def __init__(self, report_builder: AuditReportBuilder):
        self.builder = report_builder
        self.status = PortStatus(
            "AuditAdapter", "dkp_court.audit", IntegrationStatus.ACTIVE,
            "verifiable reports with digests; citation verification against "
            "the corpus")

    def build_report(self, *a, **kw):
        return self.builder.build(*a, **kw)


class DKPOSAdapter:
    """DKP-OS integration port (Command Registry, Event Bus, Capability
    Registry, Permission Manager, Sandbox Manager, Task Scheduler, Storage,
    Identity and Audit Services contracts).

    The dkp-os repository (github.com/anahronic/dkp-os) was audited: it is
    a desktop reader/editor application (DKPReadEditor), not a service
    platform exposing the architecture contracts listed above; no stable
    public API exists to integrate against.  Status: INTEGRATION_PENDING.
    """
    def __init__(self):
        self.status = PortStatus(
            "DKPOSAdapter", "none",
            IntegrationStatus.INTEGRATION_PENDING,
            "audited github.com/anahronic/dkp-os (DKPReadEditor desktop "
            "app); the Command Registry/Event Bus/Capability Registry "
            "service contracts are not implemented there; DKP Court "
            "operates fully without DKP-OS and does not modify that repo")

    def capabilities(self) -> Dict[str, str]:
        return {"status": self.status.status,
                "detail": self.status.detail}


def integration_matrix() -> Dict[str, Dict[str, str]]:
    """Machine-readable INTEGRATION_MATRIX payload."""
    from ..corpus.search import LegalSearch
    dummy = None
    adapters = [
        DefaultSimulationAdapter(),
        JusticeEngineAdapter(),
        OracleAdapter(),
        AIProviderAdapter(),
        ComputeEngineAdapter(),
        IdentityAdapter(),
        # StorageAdapter and AuditAdapter need instances; describe statically
    ]
    matrix = {a.status.port: {"implementation": a.status.implementation,
                             "status": a.status.status,
                             "detail": a.status.detail}
              for a in adapters}
    matrix["StorageAdapter"] = {
        "implementation": "SQLite + FTS5",
        "status": IntegrationStatus.ACTIVE,
        "detail": "local transactional storage; swappable"}
    matrix["AuditAdapter"] = {
        "implementation": "dkp_court.audit",
        "status": IntegrationStatus.ACTIVE,
        "detail": "verifiable reports; citation verification"}
    matrix["DKPOSAdapter"] = {
        "implementation": "none",
        "status": IntegrationStatus.INTEGRATION_PENDING,
        "detail": "dkp-os audited; no service contracts to integrate; "
                  "system functions fully without it"}
    return matrix
