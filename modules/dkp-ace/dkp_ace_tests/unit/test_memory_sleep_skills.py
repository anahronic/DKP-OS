# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit-тесты сервисов памяти, сна и навыков (ACE-R07/R08/R10)."""
import json
import zipfile
from datetime import timedelta

import pytest

from dkp_ace.domain import (MemoryKind, MemoryRecord, SkillState,
                            Verification, to_iso, utc_now)
from dkp_ace.domain.errors import Error, ErrorCode


class TestMemoryService:
    def test_put_list_search_roundtrip(self, services):
        space = services.ctx.user_space
        record = services.memory.observe(space, "Факт про sqlite хранение",
                                          subject="storage")
        assert services.memory.list_records(space)
        results = services.memory.search(space, "sqlite хранение")
        assert any(r["record_id"] == record.record_id for r in results)

    def test_scope_isolation(self, services):
        user = services.ctx.user_space
        project = "project:p1"
        services.memory.observe(project, "Проектный секретный факт: alpha",
                                subject="project")
        # из другого пространства не находим и не читаем
        results = services.memory.search(user, "alpha факт")
        assert not results
        record = services.memory.list_records(project)[0]
        with pytest.raises(Error) as err:
            services.memory.get(record.record_id, user)
        assert err.value.code == ErrorCode.MEMORY_SCOPE_DENIED

    def test_invalid_space_rejected(self, services):
        with pytest.raises(Error):
            services.memory.observe("global", "запись", subject="x")

    def test_contradiction_marks_both(self, services):
        space = services.ctx.user_space
        first = services.memory.put(MemoryRecord(
            space=space, kind=MemoryKind.SEMANTIC,
            content="Версия 1", subject="version",
            verification=Verification.VERIFIED))
        second = services.memory.put(MemoryRecord(
            space=space, kind=MemoryKind.SEMANTIC,
            content="Версия 2", subject="version"))
        # обе записи помечены contradicted; ничего не перезаписано
        first_after = services.memory.get(first.record_id)
        second_after = services.memory.get(second.record_id)
        assert first_after.verification == Verification.CONTRADICTED
        assert second_after.verification == Verification.CONTRADICTED
        assert first_after.content == "Версия 1"
        assert second_after.content == "Версия 2"

    def test_ttl_expiry(self, services):
        space = services.ctx.user_space
        record = MemoryRecord(
            space=space, content="Временная запись",
            expires_at=to_iso(utc_now() - timedelta(minutes=1)))
        services.memory.put(record)
        assert not services.memory.list_records(space)
        assert services.memory.sweep_expired() == 1
        with pytest.raises(Error):
            services.memory.get(record.record_id, space)

    def test_secrets_rejected_on_input(self, services):
        space = services.ctx.user_space
        for secret in ("api_key=abc123", "my password is hunter2",
                       "BEGIN PRIVATE KEY data"):
            with pytest.raises(Error) as err:
                services.memory.observe(space, secret, subject="s")
            assert err.value.code == ErrorCode.INVALID_SCHEMA

    def test_verify_evidence(self, services):
        space = services.ctx.user_space
        record = services.memory.observe(space, "Проверяемый факт",
                                          subject="f")
        verified = services.memory.verify(record.record_id, "source/1")
        assert verified.verification == Verification.VERIFIED
        assert "source/1" in verified.evidence_refs

    def test_delete_removes_from_search(self, services):
        space = services.ctx.user_space
        record = services.memory.observe(space, "Уникальный маркер zzqq",
                                          subject="del")
        assert services.memory.search(space, "zzqq")
        services.memory.delete(record.record_id, space)
        assert not services.memory.search(space, "zzqq")
        with pytest.raises(Error):
            services.memory.get(record.record_id, space)

    def test_parametric_memory_is_metadata_only(self, services):
        space = services.ctx.user_space
        record = services.memory.put(MemoryRecord(
            space=space, kind=MemoryKind.PARAMETRIC,
            content="x" * 5000, subject="adapter"))
        assert len(record.content) <= 2000
        assert "metadata only" in record.payload.get("note", "")

    def test_retrieval_context_verified_only(self, services):
        space = services.ctx.user_space
        verified = services.memory.observe(space, "Проверенный факт про сон",
                                            subject="sleep")
        services.memory.verify(verified.record_id, "src")
        record = services.memory.observe(space, "Непроверенный факт про сон",
                                          subject="sleep2")
        context = services.memory.retrieval_context(space, "сон")
        assert "сон" in context
        # непроверенные не включаются
        assert record.record_id not in context


class TestSleepService:
    def test_full_cycle_phases_and_journal(self, services):
        services.memory.observe(services.ctx.user_space, "Наблюдение 1",
                                 subject="a")
        report = services.sleep.start(budget_seconds=20)
        assert report["status"] == "completed"
        assert report["phases"] == ["quiesce", "sleep", "dream", "verify",
                                    "resume"]
        journal = services.sleep.journal()
        phases = [e["phase"] for e in journal]
        assert "sleep" in phases and "dream" in phases

    def test_dedup(self, services):
        space = services.ctx.user_space
        services.memory.observe(space, "Дубликат", subject="d")
        services.memory.observe(space, "Дубликат", subject="d")
        report = services.sleep.start(budget_seconds=10)
        assert report["dedup_removed"] >= 1

    def test_dream_creates_synthetic_hypotheses(self, services):
        space = services.ctx.user_space
        for i in range(3):
            services.memory.observe(space, f"Событие по теме X {i}",
                                    subject="theme-x")
        report = services.sleep.start(budget_seconds=10)
        assert report["hypotheses"] >= 1
        # гипотезы — в СИНТЕТИЧЕСКОМ пространстве, не факты
        synthetic = services.memory.list_records("synthetic:dream",
                                                  limit=10)
        assert synthetic
        assert all(r.verification == Verification.SYNTHETIC
                   for r in synthetic)
        assert all(r.content.startswith("[SYNTH]") for r in synthetic)

    def test_synthetic_never_becomes_fact(self, services):
        space = services.ctx.user_space
        for i in range(3):
            services.memory.observe(space, f"Событие Y {i}", subject="y")
        services.sleep.start(budget_seconds=10)
        synthetic = services.memory.list_records("synthetic:dream")[0]
        with pytest.raises(Error) as err:
            services.memory.verify(synthetic.record_id, "test")
        assert err.value.code == ErrorCode.INVALID_STATE

    def test_cancel(self, services):
        services.memory.observe(services.ctx.user_space, "т", subject="t")
        # отмена после старта: цикл короткий; отмена вне цикла — no-op
        result = services.sleep.cancel("test")
        assert result["status"] == "not_running"

    def test_checkpoint_saved(self, services):
        services.memory.observe(services.ctx.user_space, "т", subject="t")
        services.sleep.start(budget_seconds=10)
        checkpoint = services.sleep.resume_from_checkpoint()
        assert checkpoint is not None
        assert "recommendation" in checkpoint


class DkpOsChecker:
    """Двойник проверки подписи DKP OS (служба signing, D-083): вычисленный
    хостом статус и хеш проверенного пакета; ``trust`` — доверие ключу."""

    def __init__(self):
        self.status, self.sha, self.trust = "verified", None, True

    def verify(self, path):
        import hashlib
        with open(path, "rb") as fh:
            sha = hashlib.sha256(fh.read()).hexdigest()
        return {"status": self.status, "key_id": "k" * 16,
                "publisher": "Издатель", "reason": "",
                "checked_at": "2026-12-09T00:00:00Z",
                "package_sha256": self.sha or sha}

    def trusted(self, key_id):
        return self.trust and key_id == "k" * 16


class TestSkillService:
    def _make_package(self, tmp_path, name="Demo Skill", version=1,
                      overrides=None, include_signature=None) -> str:
        manifest = {
            "name": name, "version": version,
            "applicability": "Для задач X", "tests_ref": "tests.json",
            "license": "AGPL-3.0-or-later",
            "source": {"kind": "contribution", "ref": "contrib-1"},
            "provenance": {"authors": [], "ai": {"provider": "test"}},
            "executable": False,
            "tags": ["demo"], "compatibility": {"dkp_ce_min": "0.1.0"},
            "dependencies": [], "metadata": {"m": 1},
            "origin": {"type": "contribution"},
            "payload": {"content": "инструкция"},
        }
        if include_signature:
            manifest["signature"] = include_signature
        manifest.update(overrides or {})
        path = str(tmp_path / f"{name.replace(' ', '_')}.zip")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("skill.json",
                        json.dumps(manifest, ensure_ascii=False))
            zf.writestr("payload.json", "{}")
        return path

    def test_import_quarantines_unsigned(self, services, tmp_path):
        path = self._make_package(tmp_path)
        skill = services.skills.import_package(path, reviewer_verified=True)
        # неподписанный → карантин, даже при подтверждённом источнике
        assert skill.state == SkillState.QUARANTINED

    def test_import_quarantines_unverified_source(self, services, tmp_path):
        path = self._make_package(
            tmp_path, include_signature={"status": "verified",
                                         "key_id": "k", "sig": "s"})
        skill = services.skills.import_package(path, reviewer_verified=False)
        assert skill.state == SkillState.QUARANTINED

    def test_activate_requires_verified_signature(self, services, tmp_path):
        path = self._make_package(tmp_path)
        skill = services.skills.import_package(path, reviewer_verified=True)
        with pytest.raises(Error) as err:
            services.skills.activate(skill.skill_id)
        assert err.value.code == ErrorCode.SKILL_QUARANTINED

    def test_executable_requires_sandbox(self, services, tmp_path):
        path = self._make_package(
            tmp_path, include_signature={"status": "verified",
                                         "key_id": "k", "sig": "s"},
            overrides={"executable": True})
        skill = services.skills.import_package(path, reviewer_verified=True)
        # подпись «verified» из входного JSON не доверяется (ACE-R10):
        # состояние — карантин, активация требует песочницы
        with pytest.raises(Error):
            services.skills.activate(skill.skill_id)

    def test_path_traversal_rejected(self, services, tmp_path):
        path = str(tmp_path / "evil.zip")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("../evil.py", "import os")
            zf.writestr("skill.json", json.dumps(
                {"name": "x", "version": 1, "applicability": "a",
                 "tests_ref": "t"}))
        with pytest.raises(Error) as err:
            services.skills.import_package(path)
        assert err.value.code == ErrorCode.SKILL_INVALID_PACKAGE

    def test_unknown_entry_rejected(self, services, tmp_path):
        path = str(tmp_path / "extra.zip")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("skill.json", json.dumps(
                {"name": "x", "version": 1, "applicability": "a",
                 "tests_ref": "t"}))
            zf.writestr("evil.sh", "#!/bin/sh")
        with pytest.raises(Error):
            services.skills.import_package(path)

    def test_symlink_rejected(self, services, tmp_path):
        path = str(tmp_path / "sym.zip")
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("skill.json", json.dumps(
                {"name": "x", "version": 1, "applicability": "a",
                 "tests_ref": "t"}))
            info = zipfile.ZipInfo("payload.json")
            info.create_system = 3
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "link")
        with pytest.raises(Error):
            services.skills.import_package(path)

    def test_zip_bomb_rejected(self, services, tmp_path):
        path = str(tmp_path / "bomb.zip")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("skill.json", json.dumps(
                {"name": "x", "version": 1, "applicability": "a",
                 "tests_ref": "t"}))
            zf.writestr("payload.json", "A" * (30 * 1024 * 1024))
        with pytest.raises(Error) as err:
            services.skills.import_package(path)
        assert err.value.code == ErrorCode.SKILL_INVALID_PACKAGE

    def test_duplicates_rejected(self, services, tmp_path):
        path = str(tmp_path / "dup.zip")
        manifest = {"name": "x", "version": 1, "applicability": "a",
                    "tests_ref": "t"}
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("skill.json", json.dumps(manifest))
            zf.writestr("skill.json", json.dumps(manifest))
        with pytest.raises(Error):
            services.skills.import_package(path)

    def test_self_declared_signature_is_ignored(self, services, tmp_path):
        """ACE-S02: «verified» в манифесте — не подпись; без проверки DKP OS
        навык остаётся в карантине, а статус — unsigned."""
        path = self._make_package(
            tmp_path, include_signature={"status": "verified",
                                         "key_id": "k", "sig": "s"})
        skill = services.skills.import_package(path, reviewer_verified=True)
        assert skill.state == SkillState.QUARANTINED
        assert skill.signature["status"] == "unsigned"
        with pytest.raises(Error) as err:
            services.skills.activate(skill.skill_id)
        assert err.value.code == ErrorCode.SKILL_QUARANTINED

    def test_signature_status_comes_only_from_dkp_os(self, services,
                                                     tmp_path):
        """ACE-S02: статус и издатель — из проверки DKP OS; снятое после
        импорта доверие запрещает активацию; пакет, изменившийся между
        проверками, не принимается."""
        checker = DkpOsChecker()
        services.ctx.signature_checker = checker
        path = self._make_package(tmp_path)
        skill = services.skills.import_package(path, reviewer_verified=True)
        assert skill.state == SkillState.CANDIDATE
        assert skill.signature["status"] == "verified"
        assert skill.signature["publisher"] == "Издатель"
        assert skill.signature["checked_by"] == "dkp-os"
        checker.trust = False
        with pytest.raises(Error) as err:
            services.skills.activate(skill.skill_id)
        assert err.value.code == ErrorCode.SKILL_QUARANTINED
        checker.trust = True
        assert services.skills.activate(skill.skill_id).state == \
            SkillState.ACTIVE
        checker.status = "invalid"
        other = self._make_package(tmp_path, name="Other Skill")
        assert services.skills.import_package(
            other, reviewer_verified=True).state == SkillState.QUARANTINED
        checker.status, checker.sha = "verified", "0" * 64
        third = self._make_package(tmp_path, name="Third Skill")
        rec = services.skills.import_package(third, reviewer_verified=True)
        assert rec.state == SkillState.QUARANTINED
        assert rec.signature["status"] == "invalid"

    def test_revoke_cascades_to_dependents(self, services, tmp_path):
        services.ctx.signature_checker = DkpOsChecker()
        base = self._make_package(tmp_path, name="Base Skill", version=1,
                                  include_signature={"status": "verified"})
        base_skill = services.skills.import_package(base,
                                                     reviewer_verified=True)
        dep = self._make_package(
            tmp_path, name="Dep Skill",
            include_signature={"status": "verified", "key_id": "k",
                               "sig": "s"},
            overrides={"dependencies": [{
                "space": "shared", "name": "Base Skill", "version": 1}]})
        dep_skill = services.skills.import_package(dep, reviewer_verified=True)
        result = services.skills.revoke(base_skill.skill_id, "тест отзыва")
        assert base_skill.skill_id in [s.skill_id for s in
                                       services.skills.list_skills()]
        assert dep_skill.global_id in result["dependents_quarantined"]

    def test_unmet_dependency_rejected(self, services, tmp_path):
        path = self._make_package(
            tmp_path, overrides={"dependencies": [{
                "space": "shared", "name": "Нет такого", "version": 3}]})
        with pytest.raises(Error) as err:
            services.skills.import_package(path)
        assert err.value.code == ErrorCode.DEPENDENCY_UNMET

    def test_personal_memory_never_exported(self, services, tmp_path):
        record = services.memory.observe(
            services.ctx.user_space, "Личный факт zz", subject="personal")
        with pytest.raises(Error) as err:
            services.skills.make_skill_from_memory(
                record.record_id, services.ctx.user_space, "personal")
        assert err.value.code in (ErrorCode.INVALID_STATE,
                                  ErrorCode.MEMORY_SCOPE_DENIED)

    def test_export_restricted_to_shared_space(self, services, tmp_path):
        path = self._make_package(tmp_path)
        skill = services.skills.import_package(path, reviewer_verified=True)
        out = str(tmp_path / "out.zip")
        services.skills.export_skill(skill.skill_id, out)
        with zipfile.ZipFile(out) as zf:
            manifest = json.loads(zf.read("skill.json"))
            assert manifest["name"] == "Demo Skill"
            # личная память не включается
            assert "Личный факт" not in manifest.get("payload", {}).get(
                "content", "")
