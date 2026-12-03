# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Пример модуля из пакета контрактов (docs/contracts/examples) работает с действующими контрактами."""
import importlib.util
import json
from pathlib import Path

from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.commands import CommandRegistry
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.grants import PermissionManager
from dkpreadeditor.core.host import build_host_services
from dkpreadeditor.core.plugins import check_manifest, compatible
from dkpreadeditor.core.secrets import MemoryBackend, SecretStore
from dkpreadeditor.core.storage import StorageService
from dkpreadeditor.core.tasks import TaskScheduler

EXAMPLES = Path(__file__).resolve().parents[2] / "docs" / "contracts" / "examples"


def load_example():
    spec = importlib.util.spec_from_file_location("example_module", EXAMPLES / "example_module.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_example_manifest_and_module(tmp_path):
    manifest = json.loads((EXAMPLES / "dkp-plugin.json").read_text(encoding="utf-8"))
    assert check_manifest(manifest) == [] and compatible(manifest) == (True, [])
    bus, audit = EventBus(), AuditService(tmp_path / "audit", fsync=False)
    reg = CommandRegistry(bus)
    tasks = TaskScheduler(workers=2, reserve=1, bus=bus)
    secrets = SecretStore(tmp_path / "data" / "secrets", backend=MemoryBackend())
    events = []
    bus.subscribe("example.*", events.append)
    try:
        h = build_host_services(manifest, registry=reg, bus=bus, storage=StorageService(tmp_path / "data"),
                                permissions=PermissionManager(audit=audit), audit=audit, tasks=tasks,
                                granted=["command.read", "secret.read"], secrets=secrets)
        out = load_example().activate(h.services)
        assert out == {"token_available": False}
        assert (tmp_path / "data" / "example" / "state.json").exists()
        assert [e.name for e in events] == ["example.activated"]
        assert reg.execute("example.count_words", {"text": "a b c"}) == {"words": 3}
        h.deactivate()
        assert reg.get("example.count_words") is None
    finally:
        tasks.shutdown()
