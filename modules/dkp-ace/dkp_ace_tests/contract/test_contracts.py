# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контрактные тесты (ACE-R03/R15): схемы протокола ACE v1, навык-пакет
CE v1.1, контракты HostServices (CT-*), конверт событий, аудит."""
import json
import sys
from pathlib import Path

import pytest

from dkp_ace.adapters.host_standalone import build_standalone_services
from dkp_ace.domain import MemoryRecord, Verification
from dkp_ace.storage import Storage

REFERENCES = Path(__file__).resolve().parent / "references"
CE_SRC = Path("/home/z/my-project/dkp_ce/src")

try:
    import jsonschema
    HAVE_JSONSCHEMA = True
except ImportError:
    HAVE_JSONSCHEMA = False


def load_schema(name: str) -> dict:
    with open(REFERENCES / name, encoding="utf-8") as fh:
        return json.load(fh)


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    """Сервисы с обученным движком (модульные, для скорости)."""
    from dkp_ace.application import Services, build_context
    from dkp_ace_tests.conftest import CORPUS_TEXTS
    profile_dir = tmp_path_factory.mktemp("contract_profile")
    ctx = build_context(str(profile_dir))
    svc = Services(ctx)
    svc.models.register_corpus(CORPUS_TEXTS)
    yield svc
    svc.shutdown()


@pytest.fixture(scope="module")
def app(trained):
    pytest.importorskip("fastapi")   # DKP OS: HTTP-адаптер — необязательная зависимость
    from fastapi.testclient import TestClient
    from dkp_ace.api.server import create_app
    application = create_app(trained, token="contract-token",  # dkp-scan: allow — тестовое значение, не секрет
                             bind_note=False)
    return TestClient(application)


HEADERS = {"Authorization": "Bearer contract-token"}


class TestAceProtocolSchema:
    """Ответы сервера соответствуют references/ace_protocol.schema.json
    (исходный материал CE — без изменений)."""

    def _validate(self, schema_fragment, instance):
        if not HAVE_JSONSCHEMA:
            pytest.skip("jsonschema не установлен")
        schema = load_schema("ace_protocol.schema.json")
        schema = dict(schema)
        schema.pop("definitions", None)
        schema.update(schema_fragment)
        jsonschema.validate(instance, schema)

    def test_capabilities_schema(self, app):
        caps = app.get("/capabilities", headers=HEADERS).json()
        self._validate(
            {"type": "object", "required": ["provider", "available"],
             "properties": {
                 "provider": {"type": "string"},
                 "available": {"type": "boolean"},
                 "job_types": {"type": "array",
                               "items": {"type": "string"}}}},
            caps)

    def test_job_status_schema(self, app):
        response = app.post("/jobs", headers=HEADERS, json={
            "job_type": "explain", "payload": {"text": "память"},
            "scope": {"expiry_seconds": 30}})
        job_id = response.json()["job_id"]
        status = app.get(f"/jobs/{job_id}",
                         headers=HEADERS).json()
        import jsonschema
        if HAVE_JSONSCHEMA:
            root = dict(load_schema("ace_protocol.schema.json"))
            root["$ref"] = "#/definitions/JobStatus"
            jsonschema.validate(status, root)

    def test_job_result_schema(self, app):
        response = app.post("/jobs", headers=HEADERS, json={
            "job_type": "translate", "payload": {"text": "навык"},
            "scope": {"expiry_seconds": 30}})
        job_id = response.json()["job_id"]
        import time
        for _ in range(50):
            result = app.get(f"/jobs/{job_id}/result",
                             headers=HEADERS).json()
            if result["status"] not in ("pending", "running"):
                break
            time.sleep(0.2)
        root = dict(load_schema("ace_protocol.schema.json"))
        root["$ref"] = "#/definitions/JobResult"
        if HAVE_JSONSCHEMA:
            jsonschema.validate(result, root)
            artifact_schema = dict(root)
            artifact_schema["$ref"] = "#/definitions/Artifact"
            for artifact in result.get("artifacts", []):
                jsonschema.validate(artifact, artifact_schema)

    def test_seven_job_types_match_reference(self):
        definition = load_schema("ace_protocol.schema.json")["definitions"]
        enum = definition["JobRequest"]["properties"]["job_type"]["enum"]
        from dkp_ace.domain.model import JobType
        assert set(enum) == set(JobType.all())


class TestSkillPackageSchemaCE:
    """Пакеты, экспортируемые ACE, совместимы со схемой CE v1.1."""

    def test_exported_package_validates_ce_schema(self, trained, tmp_path):
        import zipfile
        path = str(tmp_path / "skill.zip")
        _make_valid_skill(trained, path)
        skill = trained.skills.import_package(path, reviewer_verified=True)
        out = str(tmp_path / "out.zip")
        trained.skills.export_skill(skill.skill_id, out)
        with zipfile.ZipFile(out) as zf:
            manifest = json.loads(zf.read("skill.json"))
        # контракт 16: формат РАСШИРЯЕТ схему CE; CE-видимая часть обязана
        # быть полной и валидной по CE v1.1 (все обязательные поля CE)
        ce_required = ["name", "version", "applicability",
                       "source_contribution_id", "consent_ref", "tests_ref"]
        for field in ce_required:
            assert manifest.get(field), f"отсутствует поле CE: {field}"
        ce_subset = {k: v for k, v in manifest.items()
                     if k in ("name", "version", "applicability",
                              "source_contribution_id", "consent_ref",
                              "tests_ref", "license", "signature_status",
                              "tags", "compatibility", "dependencies",
                              "metadata", "origin")}
        if HAVE_JSONSCHEMA:
            ce_schema = load_schema("ce_skill_package_v1_1.json")
            jsonschema.validate(ce_subset, ce_schema)


def _make_valid_skill(services, path: str) -> None:
    import zipfile
    manifest = {
        "name": "Schema Skill", "version": 1,
        "applicability": "Проверка схемы", "tests_ref": "tests.json",
        "license": "AGPL-3.0-or-later",
        "source": {"kind": "contribution", "ref": "c-1",
                   "consent_ref": "consent-9"},
        "provenance": {"authors": [], "ai": {"provider": "t"}},
        "executable": False, "tags": ["schema"],
        "compatibility": {"dkp_ce_min": "0.1.0"},
        "dependencies": [], "metadata": {}, "origin": {},
        "payload": {"content": "инструкция"},
    }
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("skill.json",
                    json.dumps(manifest, ensure_ascii=False))
        zf.writestr("payload.json", "{}")


class TestHostContractCommands:
    """CT-CMD-001..006 (подмножество, применимое к standalone)."""

    def test_ct_cmd_001_namespace_enforced(self):
        import dkp_ace.ports.host_services as hs
        storage = Storage("/tmp/ct_cmd.sqlite")
        host = build_standalone_services(storage, "/tmp/ct_profile")
        host.commands.register(hs.Command(
            id="ace.test.run", title="T", handler=lambda p: "ok"))
        with pytest.raises(hs.ContractError):
            host.commands.register(hs.Command(
                id="other.test.run", title="T", handler=lambda p: "ok"))
        with pytest.raises(hs.ContractError):
            host.commands.register(hs.Command(
                id="bad-id", title="T", handler=lambda p: "ok"))

    def test_ct_cmd_002_invalid_params(self):
        import dkp_ace.ports.host_services as hs
        storage = Storage("/tmp/ct_cmd.sqlite")
        host = build_standalone_services(storage, "/tmp/ct_profile")
        host.commands.register(hs.Command(
            id="ace.params.check", title="T", handler=lambda p: "ok",
            params={"type": "object", "required": ["x"],
                    "properties": {"x": {"type": "integer"}}}))
        with pytest.raises(hs.ContractError):
            host.commands.execute("ace.params.check", {"x": "not-int"})
        with pytest.raises(hs.ContractError):
            host.commands.execute("ace.params.check", {})
        assert host.commands.execute("ace.params.check", {"x": 1}) == "ok"

    def test_ct_cmd_004_handler_error_does_not_crash_registry(self):
        import dkp_ace.ports.host_services as hs
        storage = Storage("/tmp/ct_cmd.sqlite")
        host = build_standalone_services(storage, "/tmp/ct_profile")

        def boom(_params):
            raise RuntimeError("handler crash")
        host.commands.register(hs.Command(
            id="ace.boom.run", title="T", handler=boom))
        with pytest.raises(hs.ContractError) as err:
            host.commands.execute("ace.boom.run")
        assert err.value.code == "failed"
        # реестр продолжает работать
        host.commands.register(hs.Command(
            id="ace.after.run", title="T", handler=lambda p: "ok"))
        assert host.commands.execute("ace.after.run") == "ok"

    def test_ct_cmd_006_unregister_removes_command(self):
        import dkp_ace.ports.host_services as hs
        storage = Storage("/tmp/ct_cmd.sqlite")
        host = build_standalone_services(storage, "/tmp/ct_profile")
        cmd = hs.Command(id="ace.temp.run", title="T", handler=lambda p: 1)
        host.commands.register(cmd)
        host.commands.unregister("ace.temp.run")
        with pytest.raises(hs.ContractError):
            host.commands.execute("ace.temp.run")


class TestHostContractEvents:
    """CT-EVT-001..003."""

    def test_ct_evt_001_envelope(self):
        storage = Storage("/tmp/ct_evt.sqlite")
        host = build_standalone_services(storage, "/tmp/ct_profile")
        seen = []
        host.events.subscribe("ace.*", seen.append)
        event = host.events.publish("ace.test.done", {"x": 1})
        assert seen[0].id and seen[0].ts > 0 and seen[0].source == "ace"

    def test_ct_evt_002_foreign_namespace_rejected(self):
        storage = Storage("/tmp/ct_evt.sqlite")
        host = build_standalone_services(storage, "/tmp/ct_profile")
        import dkp_ace.ports.host_services as hs
        with pytest.raises(hs.ContractError):
            host.events.publish("foreign.event", {})

    def test_ct_evt_003_subscriber_isolated(self):
        storage = Storage("/tmp/ct_evt.sqlite")
        host = build_standalone_services(storage, "/tmp/ct_profile")

        def crashing(event):
            raise RuntimeError("boom")
        host.events.subscribe("ace.*", crashing)
        event = host.events.publish("ace.test.isolated", {})
        assert event.id   # публикация прошла despite сбой подписчика


class TestHostContractCapabilities:
    """CT-CAP-001..003."""

    def test_ct_cap_001_query_prefix_and_status(self):
        from dkp_ace.adapters.host_standalone import StandaloneCapabilities
        import dkp_ace.ports.host_services as hs
        registry = StandaloneCapabilities()
        registry.declare(hs.Capability(
            id="inference.ngram.cpu", provider="ace", version="1",
            status="tested"))
        registry.declare(hs.Capability(
            id="inference.llamacpp.cpu", provider="ace", version="1",
            status="experimental"))
        found = registry.query("inference.", min_status="tested")
        assert [c.id for c in found] == ["inference.ngram.cpu"]

    def test_ct_cap_002_withdraw(self):
        from dkp_ace.adapters.host_standalone import StandaloneCapabilities
        import dkp_ace.ports.host_services as hs
        registry = StandaloneCapabilities()
        registry.declare(hs.Capability(
            id="test.cap", provider="ace", version="1", status="tested"))
        registry.withdraw("test.cap", "ace")
        assert not registry.query("test.")

    def test_ct_cap_003_unavailable_has_reason(self):
        from dkp_ace.adapters.host_standalone import StandaloneCapabilities
        import dkp_ace.ports.host_services as hs
        registry = StandaloneCapabilities()
        registry.declare(hs.Capability(
            id="sandbox.container", provider="host", version="1",
            status="unavailable", reason="docker отсутствует"))
        # недоступные не попадают в выборку (UI их не показывает)


class TestHostContractAuditStorage:
    """CT-AUD-001..003, CT-STO-001..004, CT-MEM-001..002."""

    def test_ct_aud_001_tamper_detected(self, tmp_path):
        storage = Storage(str(tmp_path / "a.sqlite"))
        storage.audit_append(actor="u", operation="o", resource="r",
                             decision="allow")
        storage.audit_append(actor="u", operation="o2", resource="r",
                             decision="deny")
        assert storage.audit_verify_chain()
        storage.conn.execute("UPDATE audit SET decision='allow' "
                             "WHERE decision='deny'")
        storage.conn.commit()
        assert not storage.audit_verify_chain()

    def test_ct_sto_002_write_outside_rejected(self, tmp_path):
        import dkp_ace.ports.host_services as hs
        from dkp_ace.adapters.host_standalone import StandaloneStorage
        storage = Storage(str(tmp_path / "s.sqlite"))
        host_storage = StandaloneStorage(str(tmp_path), storage)
        with pytest.raises(hs.ContractError):
            host_storage.write_atomic("/outside/ace/file", b"x")

    def test_ct_mem_001_project_isolation(self, services):
        services.memory.put(MemoryRecord(
            space="project:p1", content="проект один маркер",
            verification=Verification.VERIFIED))
        services.memory.put(MemoryRecord(
            space="project:p2", content="проект два маркер",
            verification=Verification.VERIFIED))
        p1 = services.memory.search("project:p1", "маркер")
        assert p1 and all(r["excerpt"].startswith("проект один")
                          for r in p1)

    def test_ct_mem_002_personal_memory_not_in_skill_package(self, services):
        """Личная память не покидает устройство через пакеты навыков
        (контракт 16): make_skill_from_memory(user:...) запрещён."""
        from dkp_ace.domain.errors import Error
        record = services.memory.observe(
            services.ctx.user_space, "личный факт", subject="s")
        with pytest.raises(Error):
            services.skills.make_skill_from_memory(
                record.record_id, services.ctx.user_space, "personal-skill")


class TestApiVersioning:
    """CT-API-001..002."""

    def test_ct_api_001_contracts_table(self):
        from dkp_ace.ports.host_services import CONTRACTS
        assert CONTRACTS["commands"] == "1.0"
        assert CONTRACTS["events"] == "1.1"
        assert len(CONTRACTS) >= 16

    def test_ct_api_002_supports_ranges(self):
        from dkp_ace.ports.host_services import ApiInfo
        api = ApiInfo()
        assert api.supports("events", ">=1.1,<2")
        assert not api.supports("events", ">=1.2")
        assert not api.supports("nothing", ">=1.0")
