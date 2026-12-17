# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты обмена навыками локально (DEV-002 §3): проверка совместимости
версий и зависимостей, импорт пакетов v0.2.0 с метаданными, история
происхождения, отзыв и инвалидация, формат манифеста экспорта."""
import json
import zipfile

import pytest

from dkp_ce.application.skills import (SkillsService, SkillPackageError,
                                        check_compatibility, parse_semver,
                                        validate_skill_package)
from dkp_ce.domain import DomainErrorCode, Error, SkillState


def make_package(path, manifest_overrides=None, payload=None):
    manifest = {
        "name": "Pkg Skill", "version": 2,
        "applicability": "Для задач X", "tests_ref": "tests/x.py",
        "source_contribution_id": "contrib-77", "consent_ref": "consent-5",
        "license": "AGPL-3.0-or-later",
        "tags": ["alpha", "beta"],
        "compatibility": {"dkp_ce_min": "0.1.0", "dkp_ce_max": "0.3.0"},
        "dependencies": [],
        "metadata": {"author": "test", "purpose": "demo"},
        "origin": {"type": "hub", "lineage": ["contrib-77"]},
    }
    manifest.update(manifest_overrides or {})
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("skill.json", json.dumps(manifest, ensure_ascii=False))
        zf.writestr("payload.json", json.dumps(payload or {"spec": {}}))
        zf.writestr("README.md", "# test skill")
    return str(path)


class TestParseSemver:
    def test_valid(self):
        assert parse_semver("0.2.0") == (0, 2, 0)
        assert parse_semver("10.20.30") == (10, 20, 30)

    @pytest.mark.parametrize("bad", ["0.2", "v0.2.0", "x.y.z", "0.2.0.1", ""])
    def test_invalid(self, bad):
        with pytest.raises(ValueError):
            parse_semver(bad)


class TestCheckCompatibility:
    def test_compatible_package(self):
        manifest = {"compatibility": {"dkp_ce_min": "0.1.0",
                                      "dkp_ce_max": "0.3.0"},
                    "dependencies": []}
        result = check_compatibility(manifest, "0.2.0", [])
        assert result["compatible"] is True
        assert result["reasons"] == []

    def test_version_too_low(self):
        manifest = {"compatibility": {"dkp_ce_min": "0.3.0"}}
        result = check_compatibility(manifest, "0.2.0", [])
        assert result["compatible"] is False
        assert any("0.3.0" in r for r in result["reasons"])

    def test_version_too_high(self):
        manifest = {"compatibility": {"dkp_ce_max": "0.1.9"}}
        result = check_compatibility(manifest, "0.2.0", [])
        assert result["compatible"] is False
        assert any("<= 0.1.9" in r for r in result["reasons"])

    def test_bad_semver_in_manifest(self):
        manifest = {"compatibility": {"dkp_ce_min": "banana"}}
        result = check_compatibility(manifest, "0.2.0", [])
        assert result["compatible"] is False

    def _skill(self, skill_id, name="Dep", version=1, state=SkillState.ACTIVE):
        from dkp_ce.domain import Skill
        return Skill(skill_id=skill_id, source_contribution_id="c-" + skill_id,
                     name=name, version=version, applicability="A",
                     tests_ref="t", consent_ref="consent-1", state=state)

    def test_dependency_unmet_missing(self):
        manifest = {"dependencies": [{"skill_id": "missing-dep",
                                      "version_min": 1}]}
        result = check_compatibility(manifest, "0.2.0", [])
        assert result["compatible"] is False
        assert any("не установлена" in r for r in result["reasons"])

    def test_dependency_unmet_inactive(self):
        installed = [self._skill("dep-1", state=SkillState.REVOKED)]
        manifest = {"dependencies": [{"skill_id": "dep-1",
                                      "version_min": 1}]}
        result = check_compatibility(manifest, "0.2.0", installed)
        assert result["compatible"] is False
        assert any("неактивна" in r for r in result["reasons"])

    def test_dependency_version_out_of_range(self):
        installed = [self._skill("dep-1", version=3)]
        manifest = {"dependencies": [{"skill_id": "dep-1", "version_min": 1,
                                      "version_max": 2}]}
        result = check_compatibility(manifest, "0.2.0", installed)
        assert result["compatible"] is False
        assert any("вне диапазона" in r for r in result["reasons"])

    def test_dependency_ok(self):
        installed = [self._skill("dep-1", version=2)]
        manifest = {"dependencies": [{"skill_id": "dep-1", "version_min": 1,
                                      "version_max": 5}]}
        result = check_compatibility(manifest, "0.2.0", installed)
        assert result["compatible"] is True

    def test_dependency_without_skill_id(self):
        result = check_compatibility({"dependencies": [{"version_min": 1}]},
                                     "0.2.0", [])
        assert result["compatible"] is False


class TestImportV020:
    def test_import_package_with_metadata(self, services, tmp_path):
        path = make_package(tmp_path / "skill.zip")
        skill = services.skills.import_package(path, reviewer_verified=True)
        assert skill.name == "Pkg Skill"
        assert skill.version == 2
        assert skill.state == SkillState.CANDIDATE
        # v0.2.0-поля пакета сохранены в payload
        assert skill.payload["tags"] == ["alpha", "beta"]
        assert skill.payload["compatibility"]["dkp_ce_min"] == "0.1.0"
        assert skill.payload["dependencies"] == []
        assert skill.payload["metadata"]["author"] == "test"
        assert skill.payload["origin"]["type"] == "hub"
        assert skill.payload["compatibility_check"]["compatible"] is True

    def test_import_rejects_incompatible(self, services, tmp_path):
        # требует DKP-CE >= 0.3.0, локально 0.2.0
        path = make_package(tmp_path / "skill.zip",
                            {"compatibility": {"dkp_ce_min": "0.3.0"}})
        with pytest.raises(Error) as err:
            services.skills.import_package(path, reviewer_verified=True)
        assert err.value.code == DomainErrorCode.INVALID_STATE
        assert "0.3.0" in err.value.message

    def test_import_rejects_unmet_dependency(self, services, tmp_path):
        path = make_package(tmp_path / "skill.zip", {
            "dependencies": [{"skill_id": "no-such-dep", "version_min": 1}]})
        with pytest.raises(Error) as err:
            services.skills.import_package(path, reviewer_verified=True)
        assert err.value.code == DomainErrorCode.INVALID_STATE

    def test_v010_package_still_imports(self, services, tmp_path):
        """Пакет v0.1.0 (без новых полей) импортируется без изменений."""
        manifest = {
            "name": "Old Skill", "version": 1, "applicability": "A",
            "tests_ref": "t", "source_contribution_id": "c-1",
            "consent_ref": "cons-1", "license": "AGPL-3.0-or-later"}
        with zipfile.ZipFile(tmp_path / "old.zip", "w") as zf:
            zf.writestr("skill.json", json.dumps(manifest, ensure_ascii=False))
            zf.writestr("payload.json", "{}")
        skill = services.skills.import_package(str(tmp_path / "old.zip"),
                                               reviewer_verified=True)
        assert skill.name == "Old Skill"
        assert skill.payload["tags"] == []
        assert skill.payload["compatibility"] == {}

    def test_import_requires_verification(self, services, tmp_path):
        path = make_package(tmp_path / "skill.zip")
        with pytest.raises(Error) as err:
            services.skills.import_package(path, reviewer_verified=False)
        assert err.value.code == DomainErrorCode.INVALID_SIGNATURE


class TestHubSkillExchange:
    """Импорт из каталога Hub + обновления (через подставной клиент)."""

    def _fake_hub(self, monkeypatch, catalog):
        class FakeHub:
            def __init__(self):
                self.catalog = catalog

            def download_skill_package(self, skill_id):
                import io
                skill = next(s for s in self.catalog["skills"]
                             if s["skill_id"] == skill_id)
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as zf:
                    zf.writestr("skill.json", json.dumps({
                        "name": skill["name"], "version": skill["version"],
                        "applicability": "A", "tests_ref": "t",
                        "source_contribution_id": "c-1",
                        "consent_ref": "cons-1",
                        "tags": skill.get("tags", []),
                        "compatibility": {"dkp_ce_min": "0.1.0"},
                    }, ensure_ascii=False))
                    zf.writestr("payload.json", "{}")
                return buf.getvalue()

            def search_skills(self, q="", tag="", state="active",
                              latest_only=True, page=1, page_size=20):
                return self.catalog

        return FakeHub()

    def test_import_from_hub_and_check_updates(self, services, monkeypatch):
        services.settings.set_network_enabled(True, hub_url="http://127.0.0.1:9")
        catalog = {"skills": [
            {"skill_id": "hub-skill-1", "name": "Pkg Skill", "version": 2,
             "state": "active", "tags": ["x"]}]}
        services.ctx.hub = self._fake_hub(monkeypatch, catalog)
        skill = services.skills.import_from_hub("hub-skill-1",
                                               reviewer_verified=True)
        assert skill.name == "Pkg Skill"
        assert skill.version == 2
        # обновлений нет (локально уже v2)
        assert services.skills.check_hub_updates() == []
        # на hub появляется v3
        catalog["skills"][0]["version"] = 3
        updates = services.skills.check_hub_updates()
        assert len(updates) == 1
        assert updates[0]["hub_version"] == 3
        # обновление импортирует новую версию
        updated = services.skills.update_from_hub(skill.skill_id,
                                                  reviewer_verified=True)
        assert updated.version == 3
        assert services.skills.check_hub_updates() == []

    def test_import_from_hub_offline_refused(self, services):
        with pytest.raises(Error) as err:
            services.skills.import_from_hub("hub-skill-1",
                                            reviewer_verified=True)
        assert err.value.code == DomainErrorCode.NETWORK_DISABLED


class TestExportManifestV020:
    def test_export_includes_exchange_fields(self, services, synth_repo):
        """Манифест пакета-кандидата содержит поля обмена v0.2.0."""
        from dkp_ce.domain import Contribution, TaskSpec
        ctx = services.ctx
        task = TaskSpec(task_id="t-1", module="core",
                        base_commit=synth_repo["base"],
                        title="Skill source task",
                        objective="Objective for skill export",
                        claimed_skills=["python", "testing"])
        ctx.storage.tasks.save_task(task, expected_version=0)
        consent = services.settings.grant_consent("skill_export")
        contribution = Contribution(
            contribution_id="c-1", task_id="t-1", roles=["idea_author"],
            author_local_id=ctx.local_subject,
            consent_ref=consent.consent_id, artifact_hash="a" * 64,
            artifact={"spec": {"kind": "x"}, "patch": "diff --git a"},
            state="merged")
        ctx.storage.contributions.save_contribution(contribution,
                                                    expected_version=0)
        data = services.skills.export_candidate_from_contribution("c-1")
        with zipfile.ZipFile(__import__("io").BytesIO(data)) as zf:
            manifest = json.loads(zf.read("skill.json"))
        assert manifest["tags"] == ["python", "testing"]
        assert manifest["compatibility"]["dkp_ce_min"] == "0.1.0"
        assert manifest["dependencies"] == []
        assert manifest["origin"]["type"] == "contribution"
        assert manifest["metadata"]["origin_module"] == "core"
