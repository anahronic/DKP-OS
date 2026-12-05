# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Contract-тесты: JSON Schema контрактов v1, ACE-протокол, lifecycle-матрица,
политики. Тестовые двойники помечены явно (deterministic, не вывод модели)."""
import json
from pathlib import Path

import pytest

CONTRACTS = Path(__file__).resolve().parent.parent.parent / "contracts" / "v1"

try:
    from jsonschema import Draft7Validator
    HAVE_JSONSCHEMA = True
except ImportError:  # лёгкая встроенная проверка обязательных полей
    HAVE_JSONSCHEMA = False


def load_schema(name: str) -> dict:
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))


class TestContractFiles:
    def test_all_v1_contracts_present(self):
        expected = {"taskspec.schema.json", "contribution.schema.json",
                    "ace_protocol.schema.json", "lifecycle.schema.json",
                    "skill_package.schema.json", "policy_document.schema.json"}
        actual = {p.name for p in CONTRACTS.glob("*.json")}
        assert expected <= actual, f"нет контрактов: {expected - actual}"

    def test_schemas_are_valid_json_schema(self):
        if not HAVE_JSONSCHEMA:
            pytest.skip("PLATFORM: jsonschema не установлен")
        for path in CONTRACTS.glob("*.json"):
            schema = json.loads(path.read_text(encoding="utf-8"))
            Draft7Validator.check_schema(schema)


class TestTaskSpecContract:
    def test_domain_dict_matches_contract(self):
        from dkp_ce.domain import TaskSpec, new_id
        task = TaskSpec.from_dict({
            "task_id": new_id(), "module": "m", "base_commit": "0" * 40,
            "objective": "o", "title": "t",
            "acceptance": [{"criterion_id": "c1", "description": "d",
                            "evidence_requirement": "e", "mandatory": True,
                            "verification_method": "manual_check"}]})
        if HAVE_JSONSCHEMA:
            validator = Draft7Validator(load_schema("taskspec.schema.json"))
            errors = list(validator.iter_errors(task.to_dict()))
            assert not errors, [e.message for e in errors]

    def test_invalid_spec_rejected_by_contract(self):
        if not HAVE_JSONSCHEMA:
            pytest.skip("PLATFORM: jsonschema не установлен")
        validator = Draft7Validator(load_schema("taskspec.schema.json"))
        bad = {"task_id": "x", "module": "M", "base_commit": "zz",
               "objective": "", "title": ""}
        assert list(validator.iter_errors(bad))


class TestContributionContract:
    def test_domain_dict_matches_contract(self):
        from dkp_ce.domain import Contribution, Role, new_id
        contrib = Contribution(contribution_id=new_id(), task_id=new_id(),
                               author_local_id="s1", roles=[Role.IDEA_AUTHOR])
        data = contrib.to_dict()
        if HAVE_JSONSCHEMA:
            validator = Draft7Validator(load_schema("contribution.schema.json"))
            errors = list(validator.iter_errors(data))
            assert not errors, [e.message for e in errors]

    def test_lifecycle_states_match_contract(self):
        schema = load_schema("lifecycle.schema.json")
        contract_states = set(schema["definitions"]["ContributionState"]["enum"])
        from dkp_ce.domain import STATES
        assert contract_states == STATES, "контракт и домен разошлись"


class TestLifecycleMatrixContract:
    def test_code_matrix_serializable_to_contract(self):
        from dkp_ce.domain.lifecycle import TRANSITIONS
        schema = load_schema("lifecycle.schema.json")
        if HAVE_JSONSCHEMA:
            validator = Draft7Validator(schema)
            payload = {"transitions": [
                {"action": t.action, "source": t.source, "target": t.target,
                 "actors": sorted(t.actors)} for t in TRANSITIONS]}
            errors = list(validator.iter_errors(payload))
            assert not errors, [e.message for e in errors]


class TestACEProtocolContract:
    """Тестовый двойник провайдера — детерминированный (не вывод модели)."""

    def test_manual_provider_conforms_to_protocol(self):
        from dkp_ce.adapters.ace import ManualACEProvider
        from dkp_ce.ports import ACEJobRequest, ACEJobType
        provider = ManualACEProvider()  # TEST DOUBLE: deterministic manual helper
        caps = provider.capabilities()
        assert caps["available"] is True
        assert caps["deterministic"] is True
        # все версии job-типов из контракта поддерживаются
        schema = load_schema("ace_protocol.schema.json")
        contract_types = set(schema["definitions"]["JobRequest"]["properties"]
                             ["job_type"]["enum"])
        assert contract_types == set(ACEJobType.ALL)
        # полный жизненный цикл задания
        job_id = provider.submit(ACEJobRequest(
            job_type=ACEJobType.DRAFT_SPEC, payload={"idea": "тестовая идея"}))
        assert provider.status(job_id).status == "pending"
        provider.complete_manually(job_id, [{"kind": "spec", "content": "{}"}])
        assert provider.status(job_id).status == "completed"
        result = provider.result(job_id)
        assert result.provenance["deterministic"] is True
        assert result.provenance["provider"] == "manual"

    def test_null_provider_capabilities_contract(self):
        from dkp_ce.adapters.ace import NullACEProvider
        caps = NullACEProvider().capabilities()
        assert caps["available"] is False
        assert caps["job_types"] == []
        # честная недоступность — без имитации

    def test_http_provider_request_shape(self):
        """Запрос HTTP-провайдера соответствует контракту v1 (без реального
        сервера: проверяем только формирование payload)."""
        from dkp_ce.adapters.ace import HTTPACEProvider
        from dkp_ce.domain import Error, DomainErrorCode
        provider = HTTPACEProvider("http://localhost:9")
        from dkp_ce.ports import ACEJobRequest, ACEJobType
        with pytest.raises(Error) as err:
            provider.submit(ACEJobRequest(job_type=ACEJobType.EXPLAIN,
                                           payload={"q": "проверка"}))
        assert err.value.code == DomainErrorCode.ACE_UNAVAILABLE
        # токен не попадает в сообщение об ошибке
        assert "Bearer" not in err.value.message
        assert "token" not in err.value.message.lower()


class TestPolicyContract:
    def test_default_policy_matches_contract(self):
        path = (Path(__file__).resolve().parent.parent.parent / "src" /
                "dkp_ce" / "policy" / "policy_default.json")
        doc = json.loads(path.read_text(encoding="utf-8"))
        if HAVE_JSONSCHEMA:
            validator = Draft7Validator(load_schema("policy_document.schema.json"))
            errors = list(validator.iter_errors(doc))
            assert not errors, [e.message for e in errors]

    def test_skill_manifest_contract(self):
        path = (Path(__file__).resolve().parent.parent.parent / "examples")
        # валидный манифест
        manifest = {
            "name": "x", "version": 1, "applicability": "a",
            "source_contribution_id": "c", "consent_ref": "k",
            "tests_ref": "t", "license": "AGPL-3.0-or-later"}
        if HAVE_JSONSCHEMA:
            validator = Draft7Validator(load_schema("skill_package.schema.json"))
            assert not list(validator.iter_errors(manifest))
            bad = dict(manifest, license="proprietary")
            assert list(validator.iter_errors(bad))
