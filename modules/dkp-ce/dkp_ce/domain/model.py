# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Доменная модель DKP-CE (CE-4 «Domain и данные» ТЗ §4).

Чистый Python: без Qt, без инфраструктуры, без импорта хост-ОС и без глобальных
singleton-ов (ТЗ §2). Все агрегаты сериализуемы в версионированные DTO
(``to_dict``) и восстанавливаются из них (``from_dict``) со строгой валидацией —
схемы контрактов лежат в ``contracts/v1``.

Время — только UTC (ISO-8601 с ``Z``); идентификаторы — UUID4; оптимистическая
блокировка — поле ``version``. Секреты в модели не хранятся (SECURITY_MODEL.md).
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Optional

MODULE_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ALIAS_RE = re.compile(r"^[\w\-. ]{1,64}$")


def utc_now() -> datetime:
    """Текущее время UTC (единственная точка получения времени в домене)."""
    return datetime.now(timezone.utc)


def to_iso(dt: datetime) -> str:
    """datetime -> строка ISO-8601 UTC с Z. Naive-время трактуется как UTC."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_iso(value: str) -> datetime:
    """Строка ISO-8601 (Z или +00:00) -> aware-datetime UTC. Иначе ValueError."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"Некорректное время: {value!r}")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def new_id() -> str:
    """Новый UUID v4 (строкой, для стабильности сериализации)."""
    return str(uuid.uuid4())


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(obj: Any) -> str:
    """Канонический JSON для хешей: сортировка ключей, без пробелов, ensure_ascii."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class DomainError(Exception):
    """Базовая ошибка домена. Ошибки с машинным кодом — в errors.py (ТЗ §2)."""


# ---------------------------------------------------------------------------
# Справочники (enum-значения фиксируются контрактом v1)
# ---------------------------------------------------------------------------

class RiskClass(str, Enum):
    """Класс риска задачи. CRITICAL требует двух независимых ревью (ТЗ §8)."""
    LOW = "low"
    MEDIUM = "medium"
    CRITICAL = "critical"


class ContributionType(str, Enum):
    """Доступные формы вклада (дорожная карта CE §04) — единой лестницы ценности нет."""
    BUG_REPORT = "bug_report"
    TEST = "test"
    FEATURE_IDEA = "feature_idea"
    TRANSLATION = "translation"
    ACCESSIBILITY = "accessibility"
    DESIGN = "design"
    DOCUMENTATION = "documentation"
    MEDIA_PRESET = "media_preset"
    CODE_PATCH = "code_patch"
    REVIEW = "review"
    ARCHITECTURE = "architecture"


class Role(str, Enum):
    """Роли автора вклада. Разделяем идею, код, тест, документацию и ревью (ТЗ §6)."""
    IDEA_AUTHOR = "idea_author"
    CODE_AUTHOR = "code_author"
    TEST_AUTHOR = "test_author"
    DOC_AUTHOR = "doc_author"
    REVIEWER = "reviewer"
    AI_ASSISTED = "ai_assisted"


class ConsentScope(str, Enum):
    """Явные области согласия. Согласие проверяется на каждый вид публикации."""
    PUBLISH_CONTRIBUTION = "publish_contribution"
    AI_PROCESSING = "ai_processing"
    SKILL_EXPORT = "skill_export"
    HUB_SYNC = "hub_sync"


class HelpMode(str, Enum):
    """Режимы адаптивной помощи — выбирает только человек (ТЗ §5)."""
    EXPLAIN = "explain"
    EXAMPLE = "example"
    SPLIT = "split"
    COLLABORATE = "collaborate"
    INDEPENDENT_REVIEW = "independent_review"


class EvidenceStatus(str, Enum):
    """Статус доказательства критерия. Passing — только VERIFIED и не устаревшее."""
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    STALE = "stale"
    FAILED = "failed"


class ArtifactKind(str, Enum):
    """Типы артефактов вклада."""
    PATCH = "patch"
    SPEC = "spec"
    TEST_REPORT = "test_report"
    ATTACHMENT = "attachment"


# ---------------------------------------------------------------------------
# Критерии приёмки задачи
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AcceptanceCriterion:
    """Обязательный критерий приёмки задачи: описание + требование к доказательству."""
    criterion_id: str
    description: str
    evidence_requirement: str
    mandatory: bool = True
    verification_method: str = "sandbox_test"   # sandbox_test | manual_check | external_evidence
    # CE-F05: команда проверки из утверждённой спецификации. Доказательство по критерию sandbox_test
    # записывается только по прогону этой команды; без неё критерий автоматически не подтверждается.
    test_command: str = ""

    def __post_init__(self):
        if not self.criterion_id or len(self.criterion_id) > 64:
            raise ValueError("criterion_id обязателен и не длиннее 64 символов")
        if not self.description.strip():
            raise ValueError("description критерия не может быть пустым")
        if not self.evidence_requirement.strip():
            raise ValueError("evidence_requirement критерия не может быть пустым")
        if self.verification_method not in ("sandbox_test", "manual_check", "external_evidence"):
            raise ValueError(f"Неизвестный метод проверки: {self.verification_method}")
        if self.test_command:
            if self.verification_method != "sandbox_test":
                raise ValueError("test_command допустима только для критерия sandbox_test")
            if (len(self.test_command) > 500 or self.test_command != self.test_command.strip()
                    or any(ord(ch) < 32 for ch in self.test_command)):
                raise ValueError("test_command: одна строка без управляющих символов, не длиннее 500")

    def to_dict(self) -> dict[str, Any]:
        data = {
            "criterion_id": self.criterion_id,
            "description": self.description,
            "evidence_requirement": self.evidence_requirement,
            "mandatory": self.mandatory,
            "verification_method": self.verification_method,
        }
        if self.test_command:                 # без команды — прежний вид (хеш содержимого не меняется)
            data["test_command"] = self.test_command
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AcceptanceCriterion":
        return cls(
            criterion_id=str(data["criterion_id"]),
            description=str(data["description"]),
            evidence_requirement=str(data["evidence_requirement"]),
            mandatory=bool(data.get("mandatory", True)),
            verification_method=str(data.get("verification_method", "sandbox_test")),
            test_command=str(data.get("test_command") or ""),
        )


# ---------------------------------------------------------------------------
# TaskSpec — спецификация задачи
# ---------------------------------------------------------------------------

class TaskState(str, Enum):
    """Состояние задачи в каталоге (жизненный цикл каталога, не вклада)."""
    DRAFT = "draft"
    PUBLISHED = "published"
    DEPRECATED = "deprecated"
    ARCHIVED = "archived"


@dataclass
class TaskSpec:
    """Спецификация задачи каталога (ТЗ §4). Базовый коммит пинится; критерии — список."""
    task_id: str
    module: str
    base_commit: str
    objective: str
    acceptance: list[AcceptanceCriterion] = field(default_factory=list)
    risk_class: RiskClass = RiskClass.LOW
    prerequisites: list[str] = field(default_factory=list)
    license: str = "AGPL-3.0-or-later"
    state: TaskState = TaskState.DRAFT
    title: str = ""
    language: str = "ru"
    claimed_skills: list[str] = field(default_factory=list)
    estimated_minutes: int = 30
    contribution_type: ContributionType = ContributionType.CODE_PATCH
    version: int = 1
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))
    updated_at: str = field(default_factory=lambda: to_iso(utc_now()))

    def __post_init__(self):
        if not MODULE_ID_RE.match(self.module or ""):
            raise ValueError(f"Некорректный module: {self.module!r}")
        if not self.base_commit or not re.match(r"^[0-9a-f]{7,40}$", self.base_commit):
            raise ValueError("base_commit должен быть SHA-1 hex (7..40)")
        if not self.objective.strip():
            raise ValueError("objective не может быть пустым")
        if not self.title.strip():
            raise ValueError("title не может быть пустым")
        if self.language not in ("ru", "en", "he"):
            raise ValueError("language: ru | en | he")
        if self.estimated_minutes <= 0:
            raise ValueError("estimated_minutes должен быть положительным")
        seen: set[str] = set()
        for c in self.acceptance:
            if c.criterion_id in seen:
                raise ValueError(f"Дубликат criterion_id: {c.criterion_id}")
            seen.add(c.criterion_id)
        for pre in self.prerequisites:
            if not re.match(r"^[0-9a-f-]{8,64}$", pre or ""):
                raise ValueError(f"Некорректный prerequisite: {pre!r}")
        if self.version < 1:
            raise ValueError("version >= 1")
        from_iso(self.created_at)
        from_iso(self.updated_at)
        # идентичности критериев не могут изменяться без новой версии задачи;
        # обязательные критерии нужны для CP; если их нет — CP не определён (ТЗ §5)

    # -- обязательные критерии и CP ----------------------------------------
    @property
    def mandatory_criteria(self) -> list[AcceptanceCriterion]:
        return [c for c in self.acceptance if c.mandatory]

    def mandatory_criterion(self, criterion_id: str) -> Optional[AcceptanceCriterion]:
        for c in self.mandatory_criteria:
            if c.criterion_id == criterion_id:
                return c
        return None

    # -- сериализация --------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "module": self.module,
            "base_commit": self.base_commit,
            "objective": self.objective,
            "title": self.title,
            "acceptance": [c.to_dict() for c in self.acceptance],
            "risk_class": self.risk_class.value,
            "prerequisites": list(self.prerequisites),
            "license": self.license,
            "state": self.state.value,
            "language": self.language,
            "claimed_skills": list(self.claimed_skills),
            "estimated_minutes": self.estimated_minutes,
            "contribution_type": self.contribution_type.value,
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskSpec":
        try:
            return cls(
                task_id=str(data["task_id"]),
                module=str(data["module"]),
                base_commit=str(data["base_commit"]),
                objective=str(data["objective"]),
                title=str(data.get("title", data["objective"][:80])),
                acceptance=[AcceptanceCriterion.from_dict(c) for c in data.get("acceptance", [])],
                risk_class=RiskClass(data.get("risk_class", "low")),
                prerequisites=[str(p) for p in data.get("prerequisites", [])],
                license=str(data.get("license", "AGPL-3.0-or-later")),
                state=TaskState(data.get("state", "draft")),
                language=str(data.get("language", "ru")),
                claimed_skills=[str(s) for s in data.get("claimed_skills", [])],
                estimated_minutes=int(data.get("estimated_minutes", 30)),
                contribution_type=ContributionType(data.get("contribution_type", "code_patch")),
                version=int(data.get("version", 1)),
                created_at=str(data.get("created_at", to_iso(utc_now()))),
                updated_at=str(data.get("updated_at", to_iso(utc_now()))),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Некорректная TaskSpec: {exc}") from exc

    def content_hash(self) -> str:
        """Хеш содержательного наполнения (без служебных полей и версии)."""
        payload = self.to_dict()
        for k in ("version", "created_at", "updated_at", "state", "task_id"):
            payload.pop(k, None)
        return sha256_hex(canonical_json(payload).encode("utf-8"))


# ---------------------------------------------------------------------------
# Consent — явное согласие
# ---------------------------------------------------------------------------

@dataclass
class Consent:
    """Явное согласие субъекта на область применения (ТЗ §4).

    Согласие имеет срок и может быть отозвано; публикация без действующего
    согласия запрещена на уровне сервисов и сервера.
    """
    consent_id: str
    subject: str                       # локальный субъект (id пользователя профиля)
    scope: ConsentScope
    expires_at: str
    revoked_at: Optional[str] = None
    version: int = 1
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))

    def __post_init__(self):
        if not self.subject:
            raise ValueError("subject обязателен")
        expiry = from_iso(self.expires_at)
        if expiry <= from_iso(self.created_at):
            raise ValueError("expires_at должен быть позже created_at")
        if self.revoked_at is not None:
            from_iso(self.revoked_at)
        if self.version < 1:
            raise ValueError("version >= 1")

    @property
    def active(self) -> bool:
        """Действующее согласие: не истекло и не отозвано."""
        if self.revoked_at is not None:
            return False
        return from_iso(self.expires_at) > utc_now()

    def revoke(self) -> None:
        if self.revoked_at is None:
            self.revoked_at = to_iso(utc_now())

    def active_at(self, moment: datetime) -> bool:
        """Действовало ли согласие в указанный момент (для проверки истории)."""
        if from_iso(self.created_at) > moment:
            return False
        if from_iso(self.expires_at) <= moment:
            return False
        if self.revoked_at is not None and from_iso(self.revoked_at) <= moment:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "consent_id": self.consent_id,
            "subject": self.subject,
            "scope": self.scope.value,
            "expires_at": self.expires_at,
            "revoked_at": self.revoked_at,
            "version": self.version,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Consent":
        try:
            return cls(
                consent_id=str(data["consent_id"]),
                subject=str(data["subject"]),
                scope=ConsentScope(data["scope"]),
                expires_at=str(data["expires_at"]),
                revoked_at=data.get("revoked_at"),
                version=int(data.get("version", 1)),
                created_at=str(data.get("created_at", to_iso(utc_now()))),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Некорректный Consent: {exc}") from exc

    @staticmethod
    def default_expiry(months: int = 6) -> str:
        return to_iso(utc_now() + timedelta(days=30 * months))


# ---------------------------------------------------------------------------
# Evidence — доказательство критерия
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Evidence:
    """Проверенное доказательство критерия, привязанное к точной версии артефакта.

    ТЗ §5: доказательство привязано к artifact_hash; изменение артефакта делает
    его устаревшим (STALE) и оно не считается прохождением.
    """
    criterion_id: str
    artifact_hash: str
    status: EvidenceStatus = EvidenceStatus.UNVERIFIED
    verified_by: str = ""               # "sandbox:<backend>" | "manual:<user>" | "external:<ref>"
    method: str = ""                   # как именно проверено (команда, ссылка)
    verified_at: Optional[str] = None
    details: str = ""

    def __post_init__(self):
        if not SHA256_RE.match(self.artifact_hash or ""):
            raise ValueError("artifact_hash должен быть SHA-256 hex")
        if self.status not in EvidenceStatus:
            if isinstance(self.status, str):
                object.__setattr__(self, "status", EvidenceStatus(self.status))
            else:
                raise ValueError("Некорректный status")
        if self.status == EvidenceStatus.VERIFIED and not self.verified_by:
            raise ValueError("VERIFIED требует verified_by")
        if self.verified_at is not None:
            from_iso(self.verified_at)

    @property
    def passing(self) -> bool:
        """Прохождение: только VERIFIED (STALE/FAILED/UNVERIFIED — не прохождение)."""
        return self.status == EvidenceStatus.VERIFIED

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_id": self.criterion_id,
            "artifact_hash": self.artifact_hash,
            "status": self.status.value,
            "verified_by": self.verified_by,
            "method": self.method,
            "verified_at": self.verified_at,
            "details": self.details,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Evidence":
        try:
            return cls(
                criterion_id=str(data["criterion_id"]),
                artifact_hash=str(data["artifact_hash"]),
                status=EvidenceStatus(data.get("status", "unverified")),
                verified_by=str(data.get("verified_by", "")),
                method=str(data.get("method", "")),
                verified_at=data.get("verified_at"),
                details=str(data.get("details", "")),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Некорректное Evidence: {exc}") from exc


# ---------------------------------------------------------------------------
# Attachment — вложение с согласием на публикацию
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Attachment:
    """Вложение: размер/тип/хеш, путь внутри workspace, согласие на публикацию."""
    attachment_id: str
    name: str
    size: int
    mime: str
    sha256: str
    workspace_path: str                # относительный путь внутри workspace
    publication_consent: bool = False

    def __post_init__(self):
        if not self.name or "/" in self.name or "\\" in self.name or self.name.startswith("."):
            raise ValueError("name вложения: простой файл, без пути и скрытых имён")
        if self.size <= 0 or self.size > 50 * 1024 * 1024:
            raise ValueError("size вложения: 1 байт..50 МБ")
        if not SHA256_RE.match(self.sha256 or ""):
            raise ValueError("sha256 вложения обязателен")
        if not self.workspace_path or ".." in self.workspace_path.split("/") or self.workspace_path.startswith("/"):
            raise ValueError("workspace_path: относительный путь без выхода наружу")

    def to_dict(self) -> dict[str, Any]:
        return {
            "attachment_id": self.attachment_id,
            "name": self.name,
            "size": self.size,
            "mime": self.mime,
            "sha256": self.sha256,
            "workspace_path": self.workspace_path,
            "publication_consent": self.publication_consent,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Attachment":
        try:
            return cls(
                attachment_id=str(data["attachment_id"]),
                name=str(data["name"]),
                size=int(data["size"]),
                mime=str(data["mime"]),
                sha256=str(data["sha256"]),
                workspace_path=str(data["workspace_path"]),
                publication_consent=bool(data.get("publication_consent", False)),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Некорректное Attachment: {exc}") from exc


# ---------------------------------------------------------------------------
# Contribution — вклад
# ---------------------------------------------------------------------------

@dataclass
class AIProvenance:
    """Provenance участия ИИ: провайдер, модель, job — если ИИ использовался."""
    provider: str                      # "manual" | "ace-null" | "ace-http:<endpoint-host>" | ...
    model: str
    job_id: str
    note: str = ""

    def __post_init__(self):
        if not self.provider or not self.model:
            raise ValueError("provider и model обязательны")
        if not self.job_id:
            raise ValueError("job_id обязателен")

    def to_dict(self) -> dict[str, Any]:
        return {"provider": self.provider, "model": self.model, "job_id": self.job_id, "note": self.note}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AIProvenance":
        return cls(provider=str(data["provider"]), model=str(data["model"]),
                   job_id=str(data["job_id"]), note=str(data.get("note", "")))


@dataclass
class Contribution:
    """Вклад по задаче (ТЗ §4). Артефакт пинится хешем; доказательства — к этому хешу."""
    contribution_id: str
    task_id: str
    author_alias: Optional[str] = None   # псевдоним может отсутствовать (права не теряются)
    author_local_id: str = ""           # локальный субъект профиля (приватно)
    roles: list[Role] = field(default_factory=list)
    consent_ref: Optional[str] = None
    artifact_kind: ArtifactKind = ArtifactKind.PATCH
    artifact_hash: str = ""            # SHA-256 канонического JSON артефакта
    artifact: dict[str, Any] = field(default_factory=dict)   # патч-бандл / спека / отчёт
    attachments: list[Attachment] = field(default_factory=list)
    test_evidence: list[Evidence] = field(default_factory=list)
    model_provenance: list[AIProvenance] = field(default_factory=list)
    review_refs: list[str] = field(default_factory=list)
    state: str = "draft"               # LifecycleState (строкой — см. lifecycle.py)
    version: int = 1
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))
    updated_at: str = field(default_factory=lambda: to_iso(utc_now()))

    def __post_init__(self):
        if not self.contribution_id or not self.task_id:
            raise ValueError("contribution_id и task_id обязательны")
        if not self.author_local_id:
            raise ValueError("author_local_id обязателен (приватная привязка)")
        if self.author_alias is not None and not ALIAS_RE.match(self.author_alias):
            raise ValueError("author_alias: 1..64 символа, без спецзнаков")
        if not self.roles:
            raise ValueError("roles: хотя бы одна роль")
        for r in self.roles:
            if not isinstance(r, Role):
                self.roles = [Role(x) if isinstance(x, str) else x for x in self.roles]
                break
        if self.artifact_kind not in ArtifactKind:
            if isinstance(self.artifact_kind, str):
                self.artifact_kind = ArtifactKind(self.artifact_kind)
        if self.artifact_hash and not SHA256_RE.match(self.artifact_hash):
            raise ValueError("artifact_hash должен быть SHA-256 hex")
        if self.version < 1:
            raise ValueError("version >= 1")
        from_iso(self.created_at)
        from_iso(self.updated_at)

    def evidence_for(self, criterion_id: str) -> Optional[Evidence]:
        """Последнее доказательство по критерию (свежесть проверяет caller)."""
        for ev in reversed(self.test_evidence):
            if ev.criterion_id == criterion_id:
                return ev
        return None

    def set_artifact(self, artifact: dict[str, Any], kind: ArtifactKind) -> None:
        """Смена артефакта: новый хеш, все прошлые доказательства становятся STALE."""
        self.artifact = artifact
        self.artifact_kind = kind
        self.artifact_hash = sha256_hex(canonical_json(artifact).encode("utf-8"))
        self.test_evidence = [
            Evidence(
                criterion_id=e.criterion_id,
                artifact_hash=self.artifact_hash,
                status=EvidenceStatus.STALE,
                verified_by=e.verified_by,
                method=e.method,
                verified_at=e.verified_at,
                details=e.details,
            )
            for e in self.test_evidence
        ]

    def record_evidence(self, evidence: Evidence) -> None:
        """Записать доказательство. Хеш должен совпадать с текущим артефактом."""
        if evidence.artifact_hash != self.artifact_hash:
            raise DomainError(
                "Доказательство привязано к другой версии артефакта — "
                "изменение артефакта требует повторной проверки"
            )
        self.test_evidence = [
            e for e in self.test_evidence if e.criterion_id != evidence.criterion_id
        ] + [evidence]

    def to_dict(self) -> dict[str, Any]:
        return {
            "contribution_id": self.contribution_id,
            "task_id": self.task_id,
            "author_alias": self.author_alias,
            "author_local_id": self.author_local_id,
            "roles": [r.value for r in self.roles],
            "consent_ref": self.consent_ref,
            "artifact_kind": self.artifact_kind.value,
            "artifact_hash": self.artifact_hash,
            "artifact": self.artifact,
            "attachments": [a.to_dict() for a in self.attachments],
            "test_evidence": [e.to_dict() for e in self.test_evidence],
            "model_provenance": [p.to_dict() for p in self.model_provenance],
            "review_refs": list(self.review_refs),
            "state": self.state,
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Contribution":
        try:
            return cls(
                contribution_id=str(data["contribution_id"]),
                task_id=str(data["task_id"]),
                author_alias=data.get("author_alias"),
                author_local_id=str(data["author_local_id"]),
                roles=[Role(r) for r in data.get("roles", [])],
                consent_ref=data.get("consent_ref"),
                artifact_kind=ArtifactKind(data.get("artifact_kind", "patch")),
                artifact_hash=str(data.get("artifact_hash", "")),
                artifact=dict(data.get("artifact", {})),
                attachments=[Attachment.from_dict(a) for a in data.get("attachments", [])],
                test_evidence=[Evidence.from_dict(e) for e in data.get("test_evidence", [])],
                model_provenance=[AIProvenance.from_dict(p) for p in data.get("model_provenance", [])],
                review_refs=[str(r) for r in data.get("review_refs", [])],
                state=str(data.get("state", "draft")),
                version=int(data.get("version", 1)),
                created_at=str(data.get("created_at", to_iso(utc_now()))),
                updated_at=str(data.get("updated_at", to_iso(utc_now()))),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Некорректный Contribution: {exc}") from exc

    def public_projection(self) -> dict[str, Any]:
        """Публичная проекция: без приватного author_local_id и без приватных деталей."""
        data = self.to_dict()
        data.pop("author_local_id", None)
        return data


# ---------------------------------------------------------------------------
# Review — независимое ревью
# ---------------------------------------------------------------------------

class ReviewDecision(str, Enum):
    APPROVED = "approved"
    CHANGES_REQUESTED = "changes_requested"
    REJECTED = "rejected"


@dataclass
class Review:
    """Решение ревьюера. Отделяется от автора; саморевью запрещено (ТЗ §4, §8)."""
    review_id: str
    contribution_id: str
    reviewer_id: str                   # идентичность ревьюера (hub user или локальный субъект)
    decision: ReviewDecision
    reasons: str = ""
    artifact_digest: str = ""          # хеш артефакта на момент ревью (обязателен)
    policy_version: str = ""           # версия политики, по которой ревьюер уполномочен
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))

    def __post_init__(self):
        if not self.review_id or not self.contribution_id or not self.reviewer_id:
            raise ValueError("review_id, contribution_id, reviewer_id обязательны")
        if not isinstance(self.decision, ReviewDecision):
            self.decision = ReviewDecision(self.decision)
        if self.decision in (ReviewDecision.APPROVED, ReviewDecision.REJECTED) and not self.reasons.strip():
            raise ValueError("Для approved/rejected обязательны reasons (проверяемые причины)")
        if not SHA256_RE.match(self.artifact_digest or ""):
            raise ValueError("artifact_digest (SHA-256 хеш артефакта) обязателен")
        if not self.policy_version:
            raise ValueError("policy_version обязательна (ревью по версии политики)")
        from_iso(self.created_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "review_id": self.review_id,
            "contribution_id": self.contribution_id,
            "reviewer_id": self.reviewer_id,
            "decision": self.decision.value,
            "reasons": self.reasons,
            "artifact_digest": self.artifact_digest,
            "policy_version": self.policy_version,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Review":
        try:
            return cls(
                review_id=str(data["review_id"]),
                contribution_id=str(data["contribution_id"]),
                reviewer_id=str(data["reviewer_id"]),
                decision=ReviewDecision(data["decision"]),
                reasons=str(data.get("reasons", "")),
                artifact_digest=str(data["artifact_digest"]),
                policy_version=str(data["policy_version"]),
                created_at=str(data.get("created_at", to_iso(utc_now()))),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Некорректный Review: {exc}") from exc


# ---------------------------------------------------------------------------
# Skill — проверенный навык из вклада
# ---------------------------------------------------------------------------

class SkillState(str, Enum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    REVOKED = "revoked"
    QUARANTINED = "quarantined"


@dataclass
class Skill:
    """Карточка навыка из принятого вклада (ТЗ §4, CE-9). Отзыв источника инвалидирует."""
    skill_id: str
    source_contribution_id: str
    name: str
    version: int
    applicability: str                # условия применения
    tests_ref: str                     # ссылка на тесты (путь/хеш)
    license: str = "AGPL-3.0-or-later"
    consent_ref: str = ""
    signature_status: str = "unsigned" # unsigned | verified | invalid
    state: SkillState = SkillState.CANDIDATE
    payload: dict[str, Any] = field(default_factory=dict)   # только проверенные данные
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))

    def __post_init__(self):
        if not self.skill_id or not self.source_contribution_id:
            raise ValueError("skill_id и source_contribution_id обязательны")
        if not self.name.strip():
            raise ValueError("name навыка не пуст")
        if self.version < 1:
            raise ValueError("version >= 1")
        if not self.applicability.strip() or not self.tests_ref or not self.consent_ref:
            raise ValueError("applicability, tests_ref и consent_ref обязательны")
        if not isinstance(self.state, SkillState):
            self.state = SkillState(self.state)
        if self.signature_status not in ("unsigned", "verified", "invalid"):
            raise ValueError("signature_status: unsigned | verified | invalid")
        from_iso(self.created_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill_id": self.skill_id,
            "source_contribution_id": self.source_contribution_id,
            "name": self.name,
            "version": self.version,
            "applicability": self.applicability,
            "tests_ref": self.tests_ref,
            "license": self.license,
            "consent_ref": self.consent_ref,
            "signature_status": self.signature_status,
            "state": self.state.value,
            "payload": self.payload,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Skill":
        try:
            return cls(
                skill_id=str(data["skill_id"]),
                source_contribution_id=str(data["source_contribution_id"]),
                name=str(data["name"]),
                version=int(data["version"]),
                applicability=str(data["applicability"]),
                tests_ref=str(data["tests_ref"]),
                license=str(data.get("license", "AGPL-3.0-or-later")),
                consent_ref=str(data["consent_ref"]),
                signature_status=str(data.get("signature_status", "unsigned")),
                state=SkillState(data.get("state", "candidate")),
                payload=dict(data.get("payload", {})),
                created_at=str(data.get("created_at", to_iso(utc_now()))),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Некорректный Skill: {exc}") from exc


# ---------------------------------------------------------------------------
# AuditEvent — событие аудита
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AuditEvent:
    """Минимальное событие аудита: actor, operation, resource, decision (ТЗ §4).

    Метаданные минимальны; содержимое документов и секреты не пишутся
    (SECURITY_MODEL.md). Поле integrity — SHA-256 цепочки (prev_hash + payload),
    подделка журнала детектируется.
    """
    event_id: str
    actor: str
    operation: str
    resource: str                      # "task:<id>" | "contribution:<id>" | ...
    decision: str                      # "allow" | "deny" | "executed" | ...
    policy_version: str
    created_at: str
    correlation_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    prev_hash: str = ""
    integrity: str = ""

    def __post_init__(self):
        if not self.event_id or not self.actor or not self.operation or not self.resource:
            raise ValueError("event_id, actor, operation, resource обязательны")
        if not self.decision:
            raise ValueError("decision обязателен")
        if not self.policy_version:
            raise ValueError("policy_version обязательна")
        from_iso(self.created_at)
        if len(json.dumps(self.metadata, ensure_ascii=False)) > 4096:
            raise ValueError("metadata: максимум 4 КБ — минимум данных")

    def payload_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "actor": self.actor,
            "operation": self.operation,
            "resource": self.resource,
            "decision": self.decision,
            "policy_version": self.policy_version,
            "created_at": self.created_at,
            "correlation_id": self.correlation_id,
            "metadata": self.metadata,
            "prev_hash": self.prev_hash,
        }

    def compute_integrity(self) -> str:
        return sha256_hex(canonical_json(self.payload_dict()).encode("utf-8"))

    def to_dict(self) -> dict[str, Any]:
        data = self.payload_dict()
        data["integrity"] = self.integrity or self.compute_integrity()
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AuditEvent":
        try:
            ev = cls(
                event_id=str(data["event_id"]),
                actor=str(data["actor"]),
                operation=str(data["operation"]),
                resource=str(data["resource"]),
                decision=str(data["decision"]),
                policy_version=str(data["policy_version"]),
                created_at=str(data["created_at"]),
                correlation_id=str(data.get("correlation_id", "")),
                metadata=dict(data.get("metadata", {})),
                prev_hash=str(data.get("prev_hash", "")),
                integrity=str(data.get("integrity", "")),
            )
            object.__setattr__(ev, "integrity", data.get("integrity", "") or ev.compute_integrity())
            return ev
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Некорректный AuditEvent: {exc}") from exc

    def verify(self) -> bool:
        return self.integrity == self.compute_integrity()


# ---------------------------------------------------------------------------
# Job — фоновая операция
# ---------------------------------------------------------------------------

class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class JobBudget:
    """Бюджет задания: wall time (сек), память (МБ), процессы (ТЗ §6)."""
    wall_seconds: int = 600
    memory_mb: int = 512
    processes: int = 64
    disk_mb: int = 256

    def __post_init__(self):
        for name, value in (("wall_seconds", self.wall_seconds), ("memory_mb", self.memory_mb),
                            ("processes", self.processes), ("disk_mb", self.disk_mb)):
            if value <= 0:
                raise ValueError(f"{name} должен быть положительным")

    def to_dict(self) -> dict[str, Any]:
        return {"wall_seconds": self.wall_seconds, "memory_mb": self.memory_mb,
                "processes": self.processes, "disk_mb": self.disk_mb}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JobBudget":
        return cls(wall_seconds=int(data.get("wall_seconds", 600)),
                   memory_mb=int(data.get("memory_mb", 512)),
                   processes=int(data.get("processes", 64)),
                   disk_mb=int(data.get("disk_mb", 256)))


@dataclass
class Job:
    """Фоновая операция (тесты, ACE, синхронизация). Отменяемая (ТЗ §2)."""
    job_id: str
    job_type: str                      # sandbox_tests | ace_* | hub_sync | ...
    status: JobStatus = JobStatus.PENDING
    budget: JobBudget = field(default_factory=JobBudget)
    result_ref: str = ""               # ссылка на результат (id отчёта)
    error_code: str = ""               # машинный код ошибки, если FAILED
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))
    started_at: Optional[str] = None
    finished_at: Optional[str] = None

    def __post_init__(self):
        if not self.job_id or not self.job_type:
            raise ValueError("job_id и job_type обязательны")
        if not isinstance(self.status, JobStatus):
            self.status = JobStatus(self.status)
        from_iso(self.created_at)
        for t in (self.started_at, self.finished_at):
            if t is not None:
                from_iso(t)

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "job_type": self.job_type,
            "status": self.status.value,
            "budget": self.budget.to_dict(),
            "result_ref": self.result_ref,
            "error_code": self.error_code,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Job":
        try:
            return cls(
                job_id=str(data["job_id"]),
                job_type=str(data["job_type"]),
                status=JobStatus(data.get("status", "pending")),
                budget=JobBudget.from_dict(data.get("budget", {})),
                result_ref=str(data.get("result_ref", "")),
                error_code=str(data.get("error_code", "")),
                created_at=str(data.get("created_at", to_iso(utc_now()))),
                started_at=data.get("started_at"),
                finished_at=data.get("finished_at"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Некорректный Job: {exc}") from exc
