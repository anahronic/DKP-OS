# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Навыки (CE-9) и адаптивная помощь (CE-5).

Skills:
* происхождение, условия применения, версия, лицензия, отзыв;
* импорт только проверенных разрешённых пакетов через адаптер ACE
  (контракт candidate_skill);
* неподтверждённый/заражённый материал не принимается; отзыв источника
  инвалидирует зависимые объекты;
* личная память ACE не экспортируется (только payload с согласием).

AdaptiveHelp:
* пользователь выбирает режим помощи (explain/example/split/collaborate/
  independent_review) — ИИ не выбирает и не подсказывает «лучший» вариант
  (AI-SUBJECT 2.3: без предпочтительного ранжирования);
* при непрохождении критерия показывается фактическое расхождение и
  доступные режимы помощи;
* рекомендация следующей задачи — только по запросу, через явно
  объявленные фильтры (без персонализации).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import zipfile
from typing import Optional

from dkp_ce.domain import (Contribution, Error, DomainErrorCode, EvidenceStatus,
                           HelpMode, Skill, SkillState, new_id, sha256_hex,
                           to_iso, utc_now, Role)
from dkp_ce.domain.events import DomainEvent
from dkp_ce.adapters.ace import ManualACEProvider

# DKP OS (CE-F16): идентификатор навыка Hub — без разделителей пути и «..»
HUB_SKILL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

SKILL_PACKAGE_MAX_BYTES = 10 * 1024 * 1024
ALLOWED_SKILL_ENTRIES = ("skill.json", "payload.json", "README.md", "tests.json")

# Ключи манифеста пакета навыка v0.2.0 (все опциональны при импорте
# v0.1.0-пакетов; при экспорте заполняются всегда):
#   tags: [str], compatibility: {dkp_ce_min?, dkp_ce_max?},
#   dependencies: [{skill_id, version_min?, version_max?}],
#   metadata: {произвольные метаданные}, origin: {история происхождения}
APP_VERSION_FOR_COMPAT = "0.2.0"


class SkillPackageError(Error):
    def __init__(self, message: str):
        super().__init__(DomainErrorCode.MALICIOUS_ARCHIVE, message)


def parse_semver(value: str) -> tuple[int, int, int]:
    """Разобрать 'X.Y.Z' → (X, Y, Z). Ошибка — ValueError."""
    parts = str(value).strip().split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise ValueError(f"Ожидался semver 'X.Y.Z': {value!r}")
    return (int(parts[0]), int(parts[1]), int(parts[2]))


def _version_in_range(version: int, dep: dict) -> bool:
    v_min = int(dep.get("version_min", 1))
    v_max = int(dep.get("version_max", 10 ** 9))
    return v_min <= version <= v_max


def check_compatibility(manifest: dict, app_version: str,
                        installed: list) -> dict:
    """Проверить совместимость пакета навыка с локальным экземпляром.

    Чистая функция (тестируется без сети):
    * ``compatibility`` — диапазон версий DKP-CE (dkp_ce_min/dkp_ce_max);
    * ``dependencies`` — каждый навык-зависимость установлен локально
      и его версия в допустимом диапазоне.

    Возвращает {compatible, reasons: [строки для UI]}.
    """
    reasons: list[str] = []
    try:
        app = parse_semver(app_version)
    except ValueError:
        reasons.append(f"Локальная версия {app_version!r} не в формате X.Y.Z")
        app = None
    compat = manifest.get("compatibility") or {}
    if compat:
        if not isinstance(compat, dict):
            reasons.append("compatibility: ожидался объект {dkp_ce_min?, dkp_ce_max?}")
        else:
            for key, cmp in (("dkp_ce_min", "min"), ("dkp_ce_max", "max")):
                raw = compat.get(key)
                if not raw:
                    continue
                try:
                    bound = parse_semver(raw)
                except ValueError:
                    reasons.append(f"compatibility.{key}: {raw!r} не semver")
                    continue
                if app is None:
                    continue
                if cmp == "min" and app < bound:
                    reasons.append(
                        f"Требуется DKP-CE >= {raw}, локально {app_version}")
                if cmp == "max" and app > bound:
                    reasons.append(
                        f"Требуется DKP-CE <= {raw}, локально {app_version}")
    installed_by_id = {s.skill_id: s for s in installed}
    for dep in (manifest.get("dependencies") or [])[:20]:
        if not isinstance(dep, dict) or not dep.get("skill_id"):
            reasons.append("Зависимость без skill_id")
            continue
        target = installed_by_id.get(dep["skill_id"])
        if target is None:
            reasons.append(f"Зависимость не установлена: {dep['skill_id'][:12]}…")
            continue
        if target.state != SkillState.ACTIVE:
            reasons.append(
                f"Зависимость неактивна ({target.state.value}): "
                f"{dep['skill_id'][:12]}…")
            continue
        if not _version_in_range(target.version, dep):
            reasons.append(
                f"Версия зависимости вне диапазона: {dep['skill_id'][:12]}… "
                f"v{target.version}")
    return {"compatible": not reasons, "reasons": reasons}


def validate_skill_package(zip_path: str) -> dict:
    """Проверить пакет навыка: размер, записи zip, path traversal, схему.

    Разрешены только: skill.json (манифест), payload.json, README.md,
    tests.json. Никаких symlink, абсолютных путей, ``..`` и вложенных zip.
    """
    if not os.path.isfile(zip_path):
        raise SkillPackageError(f"Файл пакета не найден: {zip_path}")
    size = os.path.getsize(zip_path)
    if size <= 0 or size > SKILL_PACKAGE_MAX_BYTES:
        raise SkillPackageError(f"Размер пакета: 1 байт..{SKILL_PACKAGE_MAX_BYTES} байт")
    if not zipfile.is_zipfile(zip_path):     # DKP OS: повреждённый пакет — отказ, а не исключение zipfile
        raise SkillPackageError("Пакет навыка не является zip-архивом")
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        for name in names:
            if name.startswith("/") or ".." in name.split("/") or "\\" in name:
                raise SkillPackageError(f"Недопустимый путь в архиве: {name!r}")
            if name not in ALLOWED_SKILL_ENTRIES:
                raise SkillPackageError(f"Запрещённая запись в пакете: {name!r}")
            info = zf.getinfo(name)
            mode = info.external_attr >> 16
            if mode and (mode & 0o170000) == 0o120000:   # S_IFLNK
                raise SkillPackageError(f"Символическая ссылка в пакете: {name!r}")
        if "skill.json" not in names:
            raise SkillPackageError("Пакет без skill.json (манифест обязателен)")
        manifest_raw = zf.read("skill.json")
        if len(manifest_raw) > 256 * 1024:
            raise SkillPackageError("skill.json: максимум 256 КБ")
        try:
            manifest = json.loads(manifest_raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SkillPackageError(f"skill.json не читается: {exc}") from exc
        for key in ("name", "version", "applicability", "source_contribution_id",
                    "consent_ref", "tests_ref"):
            if not str(manifest.get(key, "")).strip():
                raise SkillPackageError(f"skill.json: обязательное поле {key!r}")
        if manifest.get("license", "AGPL-3.0-or-later") != "AGPL-3.0-or-later":
            raise SkillPackageError("Лицензия пакета должна быть AGPL-3.0-or-later")
        payload = zf.read("payload.json") if "payload.json" in names else b"{}"
        try:
            json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SkillPackageError(f"payload.json не читается: {exc}") from exc
        return manifest


class SkillsService:
    """Импорт, отзыв и инвалидация навыков."""

    def __init__(self, ctx):
        self._ctx = ctx

    def import_package(self, zip_path: str, reviewer_verified: bool = False,
                       skip_compatibility_check: bool = False) -> Skill:
        """Импорт пакета навыка. Только проверенные разрешённые пакеты (ТЗ §3).

        ``reviewer_verified`` — подтверждение, что источник принят (external
        verified evidence) и у импортёра есть согласие на экспорт.
        Совместимость версий и зависимости проверяются против локального
        экземпляра (v0.2.0); несовместимый пакет не импортируется.
        """
        self._ctx.policy.authorize(self._ctx.actor(), "skills.import", "skill:*")
        manifest = validate_skill_package(zip_path)
        if not reviewer_verified:
            raise Error(DomainErrorCode.INVALID_SIGNATURE,
                        "Пакет не подтверждён: требуется принятие источника "
                        "(принятый вклад с согласием на экспорт навыка)")
        compat = check_compatibility(manifest, APP_VERSION_FOR_COMPAT,
                                      self._ctx.storage.skills.list_skills())
        if not compat["compatible"] and not skip_compatibility_check:
            raise Error(DomainErrorCode.INVALID_STATE,
                        "Пакет несовместим с экземпляром: "
                        + "; ".join(compat["reasons"]))
        skill = Skill(
            skill_id=new_id(),
            source_contribution_id=manifest["source_contribution_id"],
            name=manifest["name"],
            version=int(manifest.get("version", 1)),
            applicability=manifest["applicability"],
            tests_ref=manifest["tests_ref"],
            license=manifest.get("license", "AGPL-3.0-or-later"),
            consent_ref=manifest["consent_ref"],
            signature_status="unsigned",
            state=SkillState.CANDIDATE,
            payload={"imported_from": os.path.basename(zip_path),
                     "tags": list(manifest.get("tags", []))[:16],
                     "compatibility": dict(manifest.get("compatibility", {})),
                     "dependencies": list(manifest.get("dependencies", []))[:20],
                     "metadata": dict(manifest.get("metadata", {})),
                     "origin": dict(manifest.get("origin", {})),
                     "origin_hub_skill_id": manifest.get("origin_hub_skill_id", ""),
                     "compatibility_check": compat},
        )
        self._ctx.storage.skills.save_skill(skill)
        self._ctx.events.publish(DomainEvent("skill.imported", {
            "skill_id": skill.skill_id, "name": skill.name}))
        return skill

    def export_candidate_from_contribution(self, contribution_id: str,
                                           sign: bool = False) -> bytes:
        """Сформировать пакет-кандидат из ПРИНЯТОГО вклада с согласием skill_export.

        Личная память/диалоги не включаются: только payload артефакта вклада.
        ``sign`` — подписать пакет ключом DKP-CE в службе signing DKP OS (D-083):
        DKP-ACE принимает его, если пользователь доверяет этому ключу.
        """
        self._ctx.policy.authorize(self._ctx.actor(), "skills.import", "skill:*")
        contrib = self._ctx.storage.contributions.get_contribution(contribution_id)
        if contrib is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Вклад не найден: {contribution_id}")
        if contrib.state not in ("merged", "released"):
            raise Error(DomainErrorCode.INVALID_STATE,
                        "Навык формируется только из принятого вклада (merged/released)")
        consent = (self._ctx.storage.consents.get_consent(contrib.consent_ref)
                   if contrib.consent_ref else None)
        if consent is None or not consent.active or \
                consent.scope.value != "skill_export":
            raise Error(DomainErrorCode.CONSENT_REQUIRED,
                        "Требуется действующее согласие skill_export")
        task = self._ctx.storage.tasks.get_task(contrib.task_id)
        manifest = {
            "name": (task.title if task else contribution_id)[:80],
            "version": 1,
            "applicability": task.objective[:200] if task else "",
            "source_contribution_id": contribution_id,
            "consent_ref": consent.consent_id,
            "tests_ref": f"contribution:{contribution_id}#evidence",
            "license": "AGPL-3.0-or-later",
            # v0.2.0: обмен навыками между экземплярами DKP-ACE
            "tags": list((task.claimed_skills or []) if task else [])[:16],
            "compatibility": {"dkp_ce_min": "0.1.0", "dkp_ce_max": "0.3.0"},
            "dependencies": [],
            "metadata": {"origin_module": task.module if task else "",
                         "risk_class": task.risk_class if task else "low"},
            "origin": {"type": "contribution", "instance": "local",
                       "lineage": [contribution_id]},
        }
        payload = {"spec": contrib.artifact.get("spec", {}),
                   "patch": (contrib.artifact.get("patch", "") or "")[:100000]}
        buf = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("skill.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            zf.writestr("payload.json", json.dumps(payload, ensure_ascii=False, indent=2))
            zf.writestr("README.md",
                        f"# Skill candidate: {manifest['name']}\n\n"
                        f"Source contribution: {contribution_id}\n"
                        "Personal data excluded; exported by explicit user action.\n")
        buf.seek(0)
        data = buf.read()
        if sign:
            if self._ctx.package_signer is None:
                raise Error(DomainErrorCode.INVALID_STATE,
                            "Подпись пакета — служба DKP OS: она недоступна "
                            "или право signing.sign не одобрено")
            data = self._ctx.package_signer(data)
        return data

    # -- обмен навыками с Community Hub (DEV-002 §3) -----------------------------

    def import_from_hub(self, hub_skill_id: str, reviewer_verified: bool = False,
                        skip_compatibility_check: bool = False) -> Skill:
        """Скачать пакет навыка из каталога Hub и импортировать локально.

        ``reviewer_verified`` — явное подтверждение пользователя, что источник
        принят (вклад merged/released с согласием skill_export).

        DKP OS (CE-F16): идентификатор навыка проверяется до любого использования, а файл пакета в кэше
        называется по хешу содержимого — ответ Hub не задаёт путь файла.
        """
        if not isinstance(hub_skill_id, str) or not HUB_SKILL_ID.match(hub_skill_id):
            raise Error(DomainErrorCode.INVALID_SCHEMA,
                        "Недопустимый идентификатор навыка Hub")
        if not self._ctx.network_enabled:
            raise Error(DomainErrorCode.NETWORK_DISABLED,
                        "Сеть выключена: включите сеть в настройках")
        self._ctx.policy.authorize(self._ctx.actor(), "skills.import",
                                    f"skill:{hub_skill_id}")
        package_bytes = self._ctx.hub.download_skill_package(hub_skill_id)
        if not package_bytes:
            raise Error(DomainErrorCode.INVALID_SCHEMA,
                        "Пустой пакет навыка")
        cache_dir = os.path.join(self._ctx.profile_dir, "hub_packages")
        os.makedirs(cache_dir, exist_ok=True)
        zip_path = os.path.join(cache_dir, hashlib.sha256(package_bytes).hexdigest() + ".zip")
        with open(zip_path, "wb") as fh:
            fh.write(package_bytes)
        return self.import_package(zip_path,
                                    reviewer_verified=reviewer_verified,
                                    skip_compatibility_check=skip_compatibility_check)

    def check_hub_updates(self) -> list[dict]:
        """Проверить обновления локальных навыков в каталоге Hub (по имени).

        Возвращает список {name, local_version, hub_version, hub_skill_id,
        local_skill_id} для навыков, у которых на Hub есть более новая
        активная версия. Только по явному запросу (без автосинхронизации).
        """
        if not self._ctx.network_enabled:
            raise Error(DomainErrorCode.NETWORK_DISABLED,
                        "Сеть выключена: включите сеть в настройках")
        self._ctx.policy.authorize(self._ctx.actor(), "hub.read", "hub:*")
        catalog = self._ctx.hub.search_skills(latest_only=True,
                                              page_size=100)
        by_name = {s["name"]: s for s in catalog.get("skills", [])}
        # локально учитываем только максимальную версию каждого имени
        # (обновление импортирует новую версию, старая остаётся в истории)
        latest_local: dict[str, Any] = {}
        for local in self.list_skills():
            current = latest_local.get(local.name)
            if current is None or local.version > current.version:
                latest_local[local.name] = local
        updates = []
        for name, local in latest_local.items():
            remote = by_name.get(name)
            if remote is None:
                continue
            if int(remote.get("version", 0)) > local.version \
                    and remote.get("state") == "active":
                updates.append({
                    "name": name,
                    "local_skill_id": local.skill_id,
                    "local_version": local.version,
                    "hub_skill_id": remote["skill_id"],
                    "hub_version": int(remote["version"]),
                })
        return updates

    def update_from_hub(self, local_skill_id: str,
                        reviewer_verified: bool = False) -> Skill:
        """Обновить локальный навык до последней версии из Hub.

        Импортируется новая версия (та же линия); отзыв предыдущей не
        выполняется — обе версии остаются в локальном каталоге с историей
        происхождения (origin).
        """
        local = self._ctx.storage.skills.get_skill(local_skill_id)
        if local is None:
            raise Error(DomainErrorCode.NOT_FOUND,
                        f"Навык не найден: {local_skill_id}")
        updates = self.check_hub_updates()
        match = [u for u in updates if u["local_skill_id"] == local_skill_id]
        if not match:
            raise Error(DomainErrorCode.INVALID_STATE,
                        f"Обновлений для {local.name!r} нет")
        return self.import_from_hub(match[0]["hub_skill_id"],
                                     reviewer_verified=reviewer_verified)

    def revoke(self, skill_id: str, reason: str) -> Skill:
        """Отзыв навыка с инвалидацией зависимых объектов."""
        self._ctx.policy.authorize(self._ctx.actor(), "skills.revoke", f"skill:{skill_id}")
        if not reason.strip():
            raise Error(DomainErrorCode.INVALID_SCHEMA, "Причина отзыва обязательна")
        skill = self._ctx.storage.skills.get_skill(skill_id)
        if skill is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Навык не найден: {skill_id}")
        skill.state = SkillState.REVOKED
        self._ctx.storage.skills.save_skill(skill)
        dependents = [s for s in self._ctx.storage.skills.list_skills()
                      if s.source_contribution_id == skill.source_contribution_id
                      and s.skill_id != skill_id and s.state == SkillState.ACTIVE]
        invalidated = []
        for dep in dependents:
            dep.state = SkillState.QUARANTINED
            self._ctx.storage.skills.save_skill(dep)
            invalidated.append(dep.skill_id)
        self._ctx.events.publish(DomainEvent("skill.revoked", {
            "skill_id": skill_id, "reason": reason[:200]}))
        if invalidated:
            self._ctx.events.publish(DomainEvent("skill.dependents_invalidated", {
                "skill_ids": invalidated, "source": skill_id}))
        return skill

    def list_skills(self) -> list[Skill]:
        return self._ctx.storage.skills.list_skills()


# ---------------------------------------------------------------------------
# Адаптивная помощь (CE-5)
# ---------------------------------------------------------------------------

HELP_MODE_DESCRIPTIONS = {
    HelpMode.EXPLAIN: "объяснить, что делает критерий и как его проверить",
    HelpMode.EXAMPLE: "показать пример выполнения похожей задачи",
    HelpMode.SPLIT: "разбить критерий на меньшие шаги",
    HelpMode.COLLABORATE: "совместно выполнить текущий шаг",
    HelpMode.INDEPENDENT_REVIEW: "проверить результат самостоятельно, без ИИ",
}


class AdaptiveHelpService:
    """Помощь по выбранному режиму; без моделей эмоций и удержания (ТЗ §5)."""

    def __init__(self, ctx):
        self._ctx = ctx

    def available_modes(self) -> list[dict]:
        """Доступные режимы с описаниями. Порядок фиксированный (enum), без
        «рекомендованного» варианта (AI-SUBJECT 2.3 — без предпочтений)."""
        return [{"mode": mode.value, "description": HELP_MODE_DESCRIPTIONS[mode]}
                for mode in HelpMode]

    def failed_criteria_report(self, contribution_id: str) -> dict:
        """Фактические расхождения по непройденным критериям + доступная помощь."""
        from dkp_ce.application.workspace import WorkspaceService
        cp = WorkspaceService(self._ctx).cp(contribution_id)
        failed = [
            {"criterion_id": c.criterion_id, "description": c.description,
             "status": c.status, "stale_reason": c.stale_reason}
            for c in cp.breakdown if not c.passing
        ]
        return {
            "cp": cp.as_ratio(),
            "cp_value": cp.value,
            "failed_criteria": failed,
            "available_help_modes": self.available_modes(),
        }

    def request_help(self, contribution_id: str, criterion_id: Optional[str],
                     mode: str) -> dict:
        """Запрос помощи по режиму (только по действию человека).

        С ACE: отправка задания (explain/split_task/...) через адаптер.
        Без ACE: возвращается ручной план шагов для выбранного режима —
        детерминированный текст, без имитации ответа модели.
        """
        self._ctx.policy.authorize(self._ctx.actor(), "ace.request",
                                    f"contribution:{contribution_id}")
        if mode not in (m.value for m in HelpMode):
            raise Error(DomainErrorCode.INVALID_SCHEMA, f"Неизвестный режим помощи: {mode}")
        caps = self._ctx.ace.capabilities()
        real_model = caps.get("available") and caps.get("provider") in ("http", "dkp-os")
        if not real_model:
            # null/manual провайдеры — реального инференса нет: честно
            # возвращаем детерминированный ручной план (без имитации модели)
            return {
                "mode": mode,
                "ace_available": False,
                "manual_plan": self._manual_plan(mode, criterion_id),
                "message": caps.get("message",
                                    "Реальный ACE недоступен; помощь — ручной план"),
            }
        from dkp_ce.ports import ACEJobRequest
        from dkp_ce.adapters.ace import ACEJobType
        job_map = {
            "explain": ACEJobType.EXPLAIN,
            "split": ACEJobType.SPLIT_TASK,
            "example": ACEJobType.DRAFT_SPEC,
            "collaborate": ACEJobType.PROPOSE_PATCH,
            "independent_review": ACEJobType.PROPOSE_TESTS,
        }
        # текст задачи и критерия — чтобы помощь была по существу (DKP OS, сценарий B)
        contrib = self._ctx.storage.contributions.get_contribution(contribution_id)
        task = (self._ctx.storage.tasks.get_task(contrib.task_id)
                if contrib is not None else None)
        criterion = next((c.description for c in (task.acceptance if task else [])
                          if c.criterion_id == criterion_id), "")
        request = ACEJobRequest(
            job_type=job_map[mode],
            payload={"contribution_id": contribution_id,
                     "criterion_id": criterion_id or "",
                     "objective": (task.objective if task else "")[:2000],
                     "criterion": criterion[:2000]},
            network=False)
        job_id = self._ctx.ace.submit(request)
        self._ctx.events.publish(DomainEvent("ace.requested", {
            "contribution_id": contribution_id, "mode": mode, "job_id": job_id}))
        return {"mode": mode, "ace_available": True, "job_id": job_id}

    def help_result(self, contribution_id: str, job_id: str) -> dict:
        """Ответ ИИ на запрос помощи (DKP OS, сценарий B). Пока задание идёт — ``done: False``.
        Ответ — предложение для человека: критерий подтверждает только его
        утверждённая команда (CE-F05), не ответ ИИ."""
        self._ctx.policy.authorize(self._ctx.actor(), "ace.request",
                                    f"contribution:{contribution_id}")
        state = self._ctx.ace.status(job_id)
        if state.status not in ("completed", "failed", "cancelled", "rejected"):
            return {"job_id": job_id, "status": state.status, "done": False}
        result = self._ctx.ace.result(job_id)
        answer = next((a.get("content", "") for a in result.artifacts
                       if a.get("kind") == "text"), "")
        self._ctx.events.publish(DomainEvent("ace.completed", {
            "contribution_id": contribution_id, "job_id": job_id,
            "status": result.status}))
        return {"job_id": job_id, "status": result.status, "done": True,
                "answer": answer, "provenance": dict(result.provenance),
                "message": result.message}

    def _manual_plan(self, mode: str, criterion_id: Optional[str]) -> list[str]:
        """Детерминированный ручной план (не имитация модели)."""
        target = f"критерию {criterion_id}" if criterion_id else "задаче"
        plans = {
            "explain": [
                f"Откройте текст критерия {criterion_id or ''} и требование доказательства.",
                "Проверьте вручную, выполняется ли условие на текущем файле.",
                "Опишите результат проверки в поле ручного доказательства.",
            ],
            "example": [
                "Откройте пример из черновика идеи (шаг «Примеры»).",
                "Повторите шаги примера в рабочей копии.",
                "Зафиксируйте расхождение между примером и фактическим поведением.",
            ],
            "split": [
                "Разбейте критерий на проверки: подготовка, действие, ожидание.",
                "Выполните первую проверку и запишите результат.",
                "Переходите к следующей, только когда текущая выполняется.",
            ],
            "collaborate": [
                "Импортируйте патч (вкладка «Рабочее пространство» → «Импорт патча»).",
                "Запустите тесты в песочнице и посмотрите, какие критерии прошли.",
                "Исправьте файл по замечаниям и повторите прогон.",
            ],
            "independent_review": [
                f"Самостоятельно проверьте {target} по заявленному требованию доказательства.",
                "Запишите ручное доказательство с описанием проверки.",
            ],
        }
        return plans.get(mode, ["Режим недоступен."])

    def recommend_next_task(self, filters: dict) -> dict:
        """Рекомендация следующей задачи — ТОЛЬКО по запросу пользователя
        с явно объявленными фильтрами (без истории и персонализации)."""
        from dkp_ce.application.ideas import CatalogService
        declared = {
            "module": filters.get("module"),
            "skills": filters.get("skills"),
            "max_minutes": filters.get("max_minutes"),
            "language": filters.get("language"),
            "risk_class": filters.get("risk_class"),
            "contribution_type": filters.get("contribution_type"),
        }
        declared = {k: v for k, v in declared.items() if v}
        tasks = CatalogService(self._ctx).list_tasks(declared)
        return {"declared_filters": declared,
                "results": [t.to_dict() for t in tasks[:10]],
                "note": "Порядок — по дате создания; персонализация не используется."}
