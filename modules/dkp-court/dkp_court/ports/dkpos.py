# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.ports.dkpos — DKP OS integration port (ТЗ-002 §18).

STATUS: BLOCKED_ON_COORDINATOR — honest, not a stub dressed as an
integration.

What the spec requires: adapters for the core contracts of "DKP OS
ADR-0017" (HostServices, Permission Manager, Audit Service, Task
Scheduler, Workspace Manager, Storage, Agent Services).

What exists publicly (audited 2026-12-04):
  * github.com/anahronic/dkp-os — DKPReadEditor, a desktop reader/editor
    application; its architecture documentation contains ADR-0001..0012
    (Python/Qt core, Command Registry ADR-0003, Universal Engine Adapter
    ADR-0012); NO ADR-0017 exists in the repository; no service contracts
    named HostServices / Permission Manager / Task Scheduler / Workspace
    Manager / Agent Services exist there;
  * the coordinator-referenced ADR-0017 document was NOT attached to the
    task message (ТЗ-002 §18: "использовать предоставленные координатором
    документы, а не предположения").

Therefore this module deliberately contains NO invented contracts: the
adapter surface below is a capability CHECKLIST that reports BLOCKED until
the ADR-0017 document is supplied by the coordinator (see
FOUNDER_ACTIONS_REQUIRED.md).  DKP Court remains a self-sufficient product
(ТЗ-002 §18: "DKP Court должен оставаться самостоятельным продуктом").
No DKP-ACE / DKP-CE integration into DKP OS is attempted without separate
permission (§18).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List

REQUIRED_SERVICES = (
    "HostServices",
    "Permission Manager",
    "Audit Service",
    "Task Scheduler",
    "Workspace Manager",
    "Storage",
    "Agent Services",
)

AVAILABLE_PUBLIC_CONTRACTS = {
    "dkp-os ADR-0003 (Command Registry)": {
        "status": "AVAILABLE_AS_DOCUMENT",
        "note": "single command registry as the only path of action "
                "execution — documented in dkp-os; no Python service API "
                "published to integrate against",
    },
    "dkp-os ADR-0012 (Universal Engine Adapter)": {
        "status": "AVAILABLE_AS_DOCUMENT",
        "note": "engine/capability registries, supervisor, JobSpec — "
                "conceptually ACCEPTED, implementation Phase 3+ per the "
                "ADR itself; no stable transport published",
    },
}


@dataclass(frozen=True)
class DKPOSAdapterStatus:
    status: str = "BLOCKED_ON_COORDINATOR"
    detail: str = ("ADR-0017 contracts are not attached to the task and do "
                   "not exist publicly; adapters are NOT implemented on "
                   "assumptions (ТЗ-002 §18)")
    required_document: str = "DKP OS ADR-0017 (core contracts)"
    required_services: tuple = REQUIRED_SERVICES
    available_public_contracts: dict = field(default_factory=lambda: dict(
        AVAILABLE_PUBLIC_CONTRACTS))


def adapter_status() -> Dict[str, object]:
    return {
        "port": "DKPOSAdapter",
        "status": DKPOSAdapterStatus().status,
        "detail": DKPOSAdapterStatus().detail,
        "required_document": DKPOSAdapterStatus().required_document,
        "required_services": list(REQUIRED_SERVICES),
        "available_public_contracts": AVAILABLE_PUBLIC_CONTRACTS,
        "self_sufficiency": ("DKP Court operates fully without DKP-OS; "
                             "no mandatory dependency is created (§18)"),
    }
