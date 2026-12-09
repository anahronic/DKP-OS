# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Библиотека навыков (ACE-R10; контракт 16; совместимость с DKP-CE v0.2.0).

* формат пакета: ZIP со skill.json + payload.json (+ README/tests),
  схема v1.1 CE (tags/compatibility/dependencies/metadata/origin) +
  поля контракта 16 (source/provenance/executable/signature/revoked);
* глобальная идентичность навыка ``<space>/<name>@<version>`` + SHA-256
  содержимого пакета (контракт 16; идентификатор каталога Hub — данные,
  не путь: имя файла в кэше строится из хеша);
* валидация пакета: размер ZIP, число файлов, распакованный объём,
  path traversal, symlink, дубли имён, контроль хеша;
* подпись проверяет DKP OS (служба ``signing``, D-083; ACE-S02) по ключам, которым доверяет
  пользователь; поле ``signature`` манифеста не читается — пакет не может объявить себя
  подписанным. Без DKP OS проверки нет: статус ``unsigned``;
* неподписанный/непроверенный навык — ТОЛЬКО карантин и просмотр:
  исполнение невозможно (executable требует песочницы и разрешения —
  оба за интегратором; ACE-R10/R11);
* циклические/неразрешённые зависимости отклоняются;
* отзыв источника инвалидирует зависимые (карантин);
* личная память НИКОГДА не экспортируется в пакет (CT-MEM-002).
"""
from __future__ import annotations

import io
import json
import os
import zipfile
from typing import Optional

from dkp_ace.domain import (SkillRecord, SkillState, new_id, to_iso, utc_now,
                            canonical_json)
from dkp_ace.domain.errors import Error, ErrorCode

# лимиты пакета (защита от zip-бомб; ACE-R10)
MAX_PACKAGE_BYTES = 10 * 1024 * 1024
MAX_PACKAGE_FILES = 16
MAX_UNPACKED_BYTES = 20 * 1024 * 1024
ALLOWED_ENTRIES = ("skill.json", "payload.json", "README.md", "tests.json",
                   "signature.json")
# область подписи пакетов навыков DKP-ACE в службе signing DKP OS (D-083)
SIGNATURE_SCOPE = "dkp-ace.skill"
GLOBAL_ID_PREFIX = "shared"


class SkillPackageError(Error):
    def __init__(self, message: str):
        super().__init__(ErrorCode.SKILL_INVALID_PACKAGE, message)


class SkillService:
    def __init__(self, ctx):
        self._ctx = ctx

    # -- каталог ----------------------------------------------------------------

    def list_skills(self) -> list[SkillRecord]:
        self._ctx.authorize("skills.read", "skills:*")
        return self._ctx.storage.skills()

    def get(self, skill_id: str) -> SkillRecord:
        self._ctx.authorize("skills.read", "skills:*")
        record = self._ctx.storage.skill_get(skill_id)
        if record is None:
            raise Error(ErrorCode.NOT_FOUND, f"Навык не найден: {skill_id}")
        return record

    # -- импорт пакета ------------------------------------------------------------

    def import_package(self, zip_path: str, reviewer_verified: bool = False,
                       space: str = GLOBAL_ID_PREFIX) -> SkillRecord:
        """Импорт пакета навыка (формат CE v1.1 + контракт 16).

        ``reviewer_verified`` — ОТДЕЛЬНОЕ явное действие пользователя по
        подтверждению источника (не общий вопрос «импортировать?»).
        Неподтверждённый/неподписанный навык — карантин (только просмотр).
        """
        self._ctx.authorize("skills.import", "skills:*")
        manifest, package_sha256 = self._validate_package(zip_path)
        skill = self._record_from_manifest(manifest, package_sha256, space)
        # подпись не доверяется из входного JSON (ACE-R10, ACE-S02): статус
        # вычисляет DKP OS по ключам, которым доверяет пользователь
        skill.signature = self._signature(zip_path, package_sha256)
        if skill.signature.get("status") != "verified":
            skill.state = SkillState.QUARANTINED
        if not reviewer_verified:
            # неподтверждённый источник — карантин независимо от подписи
            skill.state = SkillState.QUARANTINED
        self._check_dependencies(skill)
        self._ctx.storage.skill_save(skill)
        self._ctx.bus.publish("ace.skill.imported", {
            "skill_id": skill.skill_id, "global_id": skill.global_id,
            "state": skill.state.value})
        self._ctx.storage.audit_append(
            actor="user", operation="skills.import",
            resource=f"skill:{skill.global_id}",
            decision="quarantined" if skill.state == SkillState.QUARANTINED
                     else "done",
            policy_version=self._ctx.gate.version)
        return skill

    def _validate_package(self, zip_path: str) -> tuple[dict, str]:
        if not os.path.isfile(zip_path):
            raise SkillPackageError(f"Файл пакета не найден: {zip_path}")
        size = os.path.getsize(zip_path)
        if size <= 0 or size > MAX_PACKAGE_BYTES:
            raise SkillPackageError(
                f"Размер пакета: 1..{MAX_PACKAGE_BYTES} байт (получено {size})")
        digest = _file_sha256(zip_path)
        with zipfile.ZipFile(zip_path) as zf:
            names = zf.namelist()
            if len(names) > MAX_PACKAGE_FILES:
                raise SkillPackageError(
                    f"Слишком много файлов в пакете: {len(names)} > "
                    f"{MAX_PACKAGE_FILES}")
            if len(set(names)) != len(names):
                raise SkillPackageError("Дубли имён файлов в пакете")
            unpacked = 0
            for name in names:
                if name.startswith("/") or ".." in name.split("/") or \
                        "\\" in name:
                    raise SkillPackageError(
                        f"Недопустимый путь в архиве: {name!r}")
                if name not in ALLOWED_ENTRIES:
                    raise SkillPackageError(
                        f"Запрещённая запись в пакете: {name!r} "
                        f"(разрешены {ALLOWED_ENTRIES})")
                info = zf.getinfo(name)
                mode = info.external_attr >> 16
                if mode and (mode & 0o170000) == 0o120000:
                    raise SkillPackageError(
                        f"Символическая ссылка в пакете: {name!r}")
                unpacked += info.file_size
                if unpacked > MAX_UNPACKED_BYTES:
                    raise SkillPackageError(
                        "Распакованный объём превышает "
                        f"{MAX_UNPACKED_BYTES} байт (zip-бомба?)")
            if "skill.json" not in names:
                raise SkillPackageError("Пакет без skill.json (манифест)")
            raw = zf.read("skill.json")
            if len(raw) > 256 * 1024:
                raise SkillPackageError("Манифест слишком велик")
            try:
                manifest = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise SkillPackageError(f"Манифест не читается: {exc}") from exc
        self._validate_manifest(manifest)
        return manifest, digest

    def _signature(self, zip_path: str, package_sha256: str) -> dict:
        """Статус подписи от DKP OS (служба signing, D-083). Без неё —
        ``unsigned``: автономный ACE пакеты не проверяет и не активирует."""
        checker = getattr(self._ctx, "signature_checker", None)
        if checker is None:
            return {"status": "unsigned",
                    "reason": "проверка подписи — служба DKP OS; она недоступна"}
        try:
            check = dict(checker.verify(zip_path))
        except Exception as exc:  # noqa: BLE001 — сбой проверки = не проверено
            return {"status": "invalid", "reason": str(exc)[:200]}
        if check.get("package_sha256") != package_sha256:
            return {"status": "invalid",
                    "reason": "пакет изменился во время проверки"}
        out = {k: str(check.get(k) or "")[:200] for k in
               ("status", "key_id", "publisher", "reason", "checked_at")}
        out["checked_by"] = "dkp-os"
        return out

    @staticmethod
    def _validate_manifest(manifest: dict) -> None:
        for key in ("name", "version", "applicability", "tests_ref"):
            if key not in manifest:
                raise SkillPackageError(f"Манифест без поля {key}")
        if not isinstance(manifest["name"], str) or \
                not manifest["name"].strip() or \
                len(manifest["name"]) > 200:
            raise SkillPackageError("name: непустая строка до 200 символов")
        if not isinstance(manifest["version"], int) or manifest["version"] < 1:
            raise SkillPackageError("version: целое >= 1")
        if "/" in manifest["name"] or ".." in manifest["name"]:
            raise SkillPackageError("name не должен содержать разделители "
                                    "путей (контракт 16: идентификатор "
                                    "каталога — данные, не путь)")

    def _record_from_manifest(self, manifest: dict, package_sha256: str,
                              space: str) -> SkillRecord:
        # совместимость с пакетами DKP-CE v0.2.0: поля CE
        # (source_contribution_id/consent_ref) маппятся в формат
        # контракта 16, если поля контракта отсутствуют
        source = dict(manifest.get("source") or {})
        if not source.get("ref") and \
                manifest.get("source_contribution_id"):
            source = {"kind": "contribution",
                      "ref": manifest["source_contribution_id"],
                      "consent_ref": manifest.get("consent_ref", "")}
        return SkillRecord(
            skill_id=new_id(), name=manifest["name"],
            version=int(manifest["version"]), space=space,
            package_sha256=package_sha256,
            applicability=str(manifest.get("applicability", ""))[:4000],
            tests_ref=str(manifest.get("tests_ref", ""))[:500],
            source=source,
            provenance=dict(manifest.get("provenance", {})),
            license=str(manifest.get("license", "AGPL-3.0-or-later")),
            executable=bool(manifest.get("executable", False)),
            signature={},           # заполняет только проверка DKP OS
            revoked=dict(manifest.get("revoked", {})),
            state=SkillState.CANDIDATE,
            tags=list(manifest.get("tags", []))[:16],
            compatibility=dict(manifest.get("compatibility", {})),
            dependencies=list(manifest.get("dependencies", []))[:20],
            metadata=dict(manifest.get("metadata", {})),
            origin=dict(manifest.get("origin", {})),
            payload=dict(manifest.get("payload", {})))

    def _check_dependencies(self, skill: SkillRecord) -> None:
        """Зависимости по глобальному идентификатору (контракт 16);
        циклы и неразрешённые — ошибка импорта."""
        existing = {(s.space, s.name, s.version): s
                    for s in self._ctx.storage.skills()}
        chain: set[tuple] = set()
        for dep in skill.dependencies[:20]:
            dep_space = str(dep.get("space", GLOBAL_ID_PREFIX))
            dep_name = str(dep.get("name", ""))
            dep_version = int(dep.get("version", 0))
            key = (dep_space, dep_name, dep_version)
            if key not in existing:
                raise Error(ErrorCode.DEPENDENCY_UNMET,
                            f"Зависимость не установлена: "
                            f"{dep_space}/{dep_name}@{dep_version}")
            if key in chain:
                raise Error(ErrorCode.DEPENDENCY_UNMET,
                            f"Циклическая зависимость: {key}")
            chain.add(key)

    # -- активация/карантин/отзыв ------------------------------------------------------

    def activate(self, skill_id: str) -> SkillRecord:
        """Активация возможна только для подтверждённого источника и
        подписи; исполняемые навыки — только с песочницей (интегратор):
        здесь активируются только неисполняемые (данные/инструкции)."""
        self._ctx.authorize("skills.import", "skills:*")
        skill = self.get(skill_id)
        if skill.state == SkillState.QUARANTINED:
            raise Error(ErrorCode.SKILL_QUARANTINED,
                        "Навык в карантине (неподтверждённый источник или "
                        "подпись): только просмотр (ACE-R10)")
        if skill.state != SkillState.CANDIDATE:
            raise Error(ErrorCode.INVALID_STATE,
                        f"Активация из состояния {skill.state.value} "
                        "невозможна")
        if skill.signature.get("status") != "verified":
            raise Error(ErrorCode.SKILL_QUARANTINED,
                        "Навык без проверенной подписи: только карантин "
                        "(подпись проверяет DKP OS)")
        checker = getattr(self._ctx, "signature_checker", None)
        if checker is None or \
                not checker.trusted(skill.signature.get("key_id", "")):
            # пользователь мог снять доверие издателю после импорта
            raise Error(ErrorCode.SKILL_QUARANTINED,
                        "Издатель навыка не входит в доверенные DKP OS: "
                        "активация невозможна")
        if skill.executable:
            sandbox = getattr(self._ctx.host, "sandbox", None)
            if sandbox is None:
                raise Error(ErrorCode.LAB_SANDBOX_REQUIRED,
                            "Исполняемый навык требует Sandbox Manager "
                            "(контракт 6) — недоступен до интеграции")
        skill.state = SkillState.ACTIVE
        self._ctx.storage.skill_save(skill)
        return skill

    def quarantine(self, skill_id: str, reason: str) -> SkillRecord:
        self._ctx.authorize("skills.revoke", "skills:*")
        skill = self.get(skill_id)
        skill.state = SkillState.QUARANTINED
        self._ctx.storage.skill_save(skill)
        self._ctx.bus.publish("ace.skill.quarantined", {
            "skill_id": skill_id, "reason": reason[:200]})
        return skill

    def revoke(self, skill_id: str, reason: str) -> dict:
        """Отзыв с инвалидацией зависимых (карантин)."""
        self._ctx.authorize("skills.revoke", "skills:*")
        skill = self.get(skill_id)
        if len(reason) < 5:
            raise Error(ErrorCode.INVALID_SCHEMA, "Причина отзыва (5+ символов)")
        skill.state = SkillState.REVOKED
        skill.revoked = {"at": to_iso(utc_now()), "reason": reason[:500]}
        self._ctx.storage.skill_save(skill)
        dependents = []
        for other in self._ctx.storage.skills():
            for dep in other.dependencies:
                if dep.get("name") == skill.name and \
                        int(dep.get("version", 0)) == skill.version and \
                        dep.get("space", GLOBAL_ID_PREFIX) == skill.space:
                    if other.state in (SkillState.ACTIVE, SkillState.CANDIDATE):
                        other.state = SkillState.QUARANTINED
                        self._ctx.storage.skill_save(other)
                        dependents.append(other.global_id)
        self._ctx.bus.publish("ace.skill.revoked", {
            "skill_id": skill_id, "dependents": dependents})
        return {"state": "revoked", "dependents_quarantined": dependents}

    # -- экспорт ---------------------------------------------------------------------------

    def export_skill(self, skill_id: str, destination: str) -> str:
        """Экспорт пакета навыка. Личная память НИКОГДА не включается
        (контракт 16: общий каталог — только проверенные материалы)."""
        self._ctx.authorize("skills.export", "skills:*")
        skill = self.get(skill_id)
        if skill.space.startswith("user:") or \
                skill.space.startswith("project:"):
            raise Error(ErrorCode.MEMORY_SCOPE_DENIED,
                        "Личное/проектное пространство не экспортируется")
        manifest = {
            # поля CE v1.1 (обязательные для импорта в DKP-CE v0.2.0)
            "name": skill.name, "version": skill.version,
            "applicability": skill.applicability, "tests_ref": skill.tests_ref,
            "source_contribution_id": str(skill.source.get("ref", "") or
                                          skill.origin.get("ref", "")),
            "consent_ref": str(skill.source.get("consent_ref", "")),
            "license": skill.license,
            # экспортированный пакет не подписан: подпись ставит издатель
            # средствами DKP OS (служба signing), а не поле манифеста
            "signature_status": "unsigned",
            # поля контракта 16 (расширение схемы CE)
            "source": skill.source, "provenance": skill.provenance,
            "executable": skill.executable,
            "signature": {"status": "unsigned", "key_id": "", "sig": ""},
            "tags": skill.tags, "compatibility": skill.compatibility,
            "dependencies": skill.dependencies, "metadata": skill.metadata,
            "origin": skill.origin, "payload": skill.payload,
        }
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("skill.json",
                        json.dumps(manifest, ensure_ascii=False, indent=2))
            zf.writestr("payload.json",
                        json.dumps(skill.payload, ensure_ascii=False,
                                   indent=2))
            zf.writestr("README.md",
                        f"# Skill {skill.name} v{skill.version}\n\n"
                        f"Global ID: {skill.global_id}\nPackage SHA-256: "
                        f"{skill.package_sha256}\n")
        data = buffer.getvalue()
        from dkp_ace.storage.sqlite_store import write_atomic
        write_atomic(destination, data)
        return destination

    def make_skill_from_memory(self, record_id: str, space: str,
                                name: str, version: int = 1) -> SkillRecord:
        """L2: процедурное обучение — проверенная запись памяти становится
        навыком (только verified; личная память — только из общего
        пространства synthetic/shared, не user:)."""
        self._ctx.authorize("skills.import", "skills:*")
        record = self._ctx.memory.get(record_id, space)
        if record.verification.value not in ("verified",):
            raise Error(ErrorCode.INVALID_STATE,
                        "Навык создаётся только из проверенной записи "
                        f"(сейчас: {record.verification.value})")
        if space.startswith("user:"):
            raise Error(ErrorCode.MEMORY_SCOPE_DENIED,
                        "Личная память не покидает устройство (контракт 16)")
        skill = SkillRecord(
            skill_id=new_id(), name=name, version=version, space="shared",
            applicability=record.subject or "general",
            tests_ref=record.evidence_refs[0] if record.evidence_refs else "",
            source={"kind": "ace_memory", "ref": record.record_id,
                    "consent_ref": record.consent_ref},
            provenance={"authors": [], "ai": {"provider": "ace",
                                              "model": "ngram"}},
            tags=["from-memory"], origin={"type": "ace_memory",
                                           "lineage": [record.record_id]},
            payload={"content": record.content[:8000]},
            state=SkillState.QUARANTINED)   # до явной проверки источника
        self._ctx.storage.skill_save(skill)
        return skill


def _file_sha256(path: str) -> str:
    import hashlib
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
