# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Доменные модели DKP-ACE (ACE-R02: ядро без Qt; dataclass-модели).

Соответствуют дорожной карте ACE §03–§05 и контрактам 5/16:
* MemoryRecord — пять слоёв памяти с происхождением и проверкой;
* ModelInfo — каталог локальных моделей (веса НЕ входят в поставку);
* JobRecord — задания по протоколу ACE v1 (DKP-CE ⇄ DKP-ACE);
* SkillRecord — навыки: глобальная идентичность + совместимость с CE;
* DatasetRecord / AdapterRecord / SleepEntry / LabReport.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


def new_id() -> str:
    return uuid.uuid4().hex


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


# -- память (ACE-R07) --------------------------------------------------------

class MemoryKind(str, Enum):
    WORKING = "working"          # текущий контекст; короткий срок жизни
    EPISODIC = "episodic"        # события, решения, ошибки и результаты
    SEMANTIC = "semantic"        # проверенные факты и связи
    PROCEDURAL = "procedural"    # проверенные инструкции и навыки
    PARAMETRIC = "parametric"    # только МЕТАДАННЫЕ адаптеров; веса не хранятся


class Verification(str, Enum):
    """Статус проверки записи (дорожная карта §04: выводы отделены
    от наблюдений; противоречия не перезаписываются незаметно)."""
    UNVERIFIED = "unverified"
    VERIFIED = "verified"        # есть ссылка на доказательство
    CONTRADICTED = "contradicted"  # противоречие зафиксировано явно
    SYNTHETIC = "synthetic"      # DREAM: синтетические гипотезы; не факт


@dataclass
class MemoryRecord:
    """Запись долговременной памяти (ACE-R07).

    ``space`` — «user:<subject>» или «project:<id>»; изоляция обязательна.
    ``content_ref`` — путь/хеш внешнего содержимого (файлы не тащим в БД).
    """
    record_id: str = field(default_factory=new_id)
    space: str = ""
    kind: MemoryKind = MemoryKind.EPISODIC
    content: str = ""
    content_ref: str = ""
    source: str = ""                # происхождение: user|ace:<provider>|import
    subject: str = ""               # субъект записи (кто/о чём)
    project: str = ""               # область проекта (scope)
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))
    updated_at: str = ""
    expires_at: str = ""            # TTL; пусто — бессрочно
    consent_ref: str = ""           # согласие на запись/использование
    purpose: str = ""               # цель обработки
    verification: Verification = Verification.UNVERIFIED
    confidence: Optional[float] = None   # только если измерима
    revision: int = 1
    evidence_refs: list[str] = field(default_factory=list)
    parent_ids: list[str] = field(default_factory=list)
    payload: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "record_id": self.record_id, "space": self.space,
            "kind": self.kind.value, "content": self.content,
            "content_ref": self.content_ref, "source": self.source,
            "subject": self.subject, "project": self.project,
            "created_at": self.created_at, "updated_at": self.updated_at,
            "expires_at": self.expires_at, "consent_ref": self.consent_ref,
            "purpose": self.purpose,
            "verification": self.verification.value,
            "confidence": self.confidence, "revision": self.revision,
            "evidence_refs": list(self.evidence_refs),
            "parent_ids": list(self.parent_ids), "payload": dict(self.payload),
        }

    @staticmethod
    def from_dict(data: dict) -> "MemoryRecord":
        return MemoryRecord(
            record_id=data.get("record_id", new_id()),
            space=data.get("space", ""), kind=MemoryKind(data.get("kind", "episodic")),
            content=data.get("content", ""), content_ref=data.get("content_ref", ""),
            source=data.get("source", ""), subject=data.get("subject", ""),
            project=data.get("project", ""),
            created_at=data.get("created_at", to_iso(utc_now())),
            updated_at=data.get("updated_at", ""), expires_at=data.get("expires_at", ""),
            consent_ref=data.get("consent_ref", ""), purpose=data.get("purpose", ""),
            verification=Verification(data.get("verification", "unverified")),
            confidence=data.get("confidence"), revision=int(data.get("revision", 1)),
            evidence_refs=list(data.get("evidence_refs", [])),
            parent_ids=list(data.get("parent_ids", [])),
            payload=dict(data.get("payload", {})))


# -- модели (ACE-R04/R01: веса НЕ входят в поставку) --------------------------

@dataclass
class ModelInfo:
    """Каталожная запись локальной модели (GGUF и др.).

    ``sha256``/``size_bytes`` — проверка целостности файла при регистрации;
    ``license`` — явная метка лицензии модели (проверяет пользователь).
    """
    model_id: str = field(default_factory=new_id)
    name: str = ""
    path: str = ""
    family: str = ""                # архитектура (llama/qwen/…)
    quantization: str = ""          # q8_0/q4_k_m/…
    context_limit: int = 2048
    chat_template: str = ""
    sha256: str = ""
    size_bytes: int = 0
    license: str = ""
    verified: bool = False
    registered_at: str = field(default_factory=lambda: to_iso(utc_now()))

    def to_dict(self) -> dict:
        return {
            "model_id": self.model_id, "name": self.name, "path": self.path,
            "family": self.family, "quantization": self.quantization,
            "context_limit": self.context_limit,
            "chat_template": self.chat_template, "sha256": self.sha256,
            "size_bytes": self.size_bytes, "license": self.license,
            "verified": self.verified, "registered_at": self.registered_at,
        }

    @staticmethod
    def from_dict(data: dict) -> "ModelInfo":
        info = ModelInfo()
        for key, value in data.items():
            if hasattr(info, key) and not key.startswith("_"):
                setattr(info, key, value)
        if not data.get("model_id"):
            info.model_id = new_id()
        return info


# -- задания (ACE-R15, протокол ACE v1 DKP-CE) -------------------------------

class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


class JobType(str, Enum):
    DRAFT_SPEC = "draft_spec"
    EXPLAIN = "explain"
    SPLIT_TASK = "split_task"
    PROPOSE_PATCH = "propose_patch"
    PROPOSE_TESTS = "propose_tests"
    TRANSLATE = "translate"
    CANDIDATE_SKILL = "candidate_skill"

    @classmethod
    def all(cls) -> list[str]:
        return [member.value for member in cls]


@dataclass
class JobRecord:
    """Задание протокола ACE v1: вход — запрос, выход — ПРЕДЛОЖЕННЫЕ
    артефакты + provenance (применение — отдельное решение человека)."""
    job_id: str = field(default_factory=new_id)
    job_type: str = ""
    payload: dict = field(default_factory=dict)
    scope: dict = field(default_factory=dict)   # paths/network/tools/expiry
    budget: dict = field(default_factory=dict)
    subject: str = ""                            # владелец (изоляция доступа)
    status: JobStatus = JobStatus.PENDING
    message: str = ""
    progress: float = 0.0
    artifacts: list[dict] = field(default_factory=list)
    provenance: dict = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))
    updated_at: str = ""
    expires_at: str = ""

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id, "job_type": self.job_type,
            "payload": self.payload, "scope": self.scope,
            "budget": self.budget, "subject": self.subject,
            "status": self.status.value, "message": self.message,
            "progress": self.progress, "artifacts": list(self.artifacts),
            "provenance": dict(self.provenance),
            "created_at": self.created_at, "updated_at": self.updated_at,
            "expires_at": self.expires_at,
        }


# -- навыки (ACE-R10, контракт 16; совместимость с CE v0.2.0 schema 1.1) ------

class SkillState(str, Enum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    QUARANTINED = "quarantined"    # неподписанный/непроверенный — только просмотр
    REVOKED = "revoked"


@dataclass
class SkillRecord:
    """Навык ACE: глобальная идентичность ``<space>/<name>@<version>``
    (контракт 16; локальный skill_id Hub — данные, не путь)."""
    skill_id: str = field(default_factory=new_id)
    name: str = ""
    version: int = 1
    space: str = "shared"
    package_sha256: str = ""
    applicability: str = ""
    tests_ref: str = ""
    source: dict = field(default_factory=dict)     # kind/ref/consent_ref
    provenance: dict = field(default_factory=dict)  # authors/ai provider/model
    license: str = "AGPL-3.0-or-later"
    executable: bool = False
    signature: dict = field(default_factory=dict)   # status/key_id/sig
    revoked: dict = field(default_factory=dict)     # at/reason
    state: SkillState = SkillState.CANDIDATE
    tags: list[str] = field(default_factory=list)
    compatibility: dict = field(default_factory=dict)
    dependencies: list[dict] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)
    origin: dict = field(default_factory=dict)
    payload: dict = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))

    @property
    def global_id(self) -> str:
        return f"{self.space}/{self.name}@{self.version}"

    def to_dict(self) -> dict:
        return {
            "skill_id": self.skill_id, "name": self.name,
            "version": self.version, "space": self.space,
            "global_id": self.global_id,
            "package_sha256": self.package_sha256,
            "applicability": self.applicability, "tests_ref": self.tests_ref,
            "source": dict(self.source), "provenance": dict(self.provenance),
            "license": self.license, "executable": self.executable,
            "signature": dict(self.signature), "revoked": dict(self.revoked),
            "state": self.state.value, "tags": list(self.tags),
            "compatibility": dict(self.compatibility),
            "dependencies": list(self.dependencies),
            "metadata": dict(self.metadata), "origin": dict(self.origin),
            "payload": dict(self.payload), "created_at": self.created_at,
        }


# -- обучение (ACE-R09) -------------------------------------------------------

@dataclass
class DatasetRecord:
    """Датасет обучения: лицензия/согласие, хеши, разбиения
    train/validation/holdout с защитой утечки по источникам."""
    dataset_id: str = field(default_factory=new_id)
    name: str = ""
    license: str = ""
    consent_ref: str = ""
    items: int = 0
    sha256: str = ""
    splits: dict = field(default_factory=dict)   # {"train": n, ...}
    source: str = ""
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))

    def to_dict(self) -> dict:
        return {
            "dataset_id": self.dataset_id, "name": self.name,
            "license": self.license, "consent_ref": self.consent_ref,
            "items": self.items, "sha256": self.sha256,
            "splits": dict(self.splits), "source": self.source,
            "created_at": self.created_at,
        }


@dataclass
class AdapterRecord:
    """Параметрическая память (L4): МЕТАДАННЫЕ адаптера; базовые веса
    неизменны; адаптеры не подключаются автоматически."""
    adapter_id: str = field(default_factory=new_id)
    name: str = ""
    kind: str = "ngram"            # ngram | lora (рецепт) | distill (рецепт)
    base_model: str = ""
    dataset_ref: str = ""
    metrics: dict = field(default_factory=dict)   # до/после, holdout
    status: str = "experimental"   # experimental | disabled | quarantined
    enabled: bool = False          # включение — только явное решение человека
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))

    def to_dict(self) -> dict:
        return {
            "adapter_id": self.adapter_id, "name": self.name, "kind": self.kind,
            "base_model": self.base_model, "dataset_ref": self.dataset_ref,
            "metrics": dict(self.metrics), "status": self.status,
            "enabled": self.enabled, "created_at": self.created_at,
        }


# -- сон (ACE-R08) ------------------------------------------------------------

class SleepPhase(str, Enum):
    WAKE = "wake"
    QUIESCE = "quiesce"
    SLEEP = "sleep"
    DREAM = "dream"
    VERIFY = "verify"
    RESUME = "resume"


@dataclass
class SleepEntry:
    """Журнал сна: переходы, решения, бюджет, контрольные точки."""
    entry_id: str = field(default_factory=new_id)
    phase: SleepPhase = SleepPhase.WAKE
    note: str = ""
    stats: dict = field(default_factory=dict)
    at: str = field(default_factory=lambda: to_iso(utc_now()))

    def to_dict(self) -> dict:
        return {"entry_id": self.entry_id, "phase": self.phase.value,
                "note": self.note, "stats": dict(self.stats), "at": self.at}


# -- лаборатория (ACE-R11) ----------------------------------------------------

@dataclass
class LabReport:
    """Отчёт лаборатории: сравнение кандидатов внешним оценщиком.

    ``decision`` — rejected | eligible_for_human_review (никогда auto-apply).
    """
    report_id: str = field(default_factory=new_id)
    run_id: str = ""
    candidate_id: str = ""
    metrics: dict = field(default_factory=dict)
    decision: str = "rejected"
    evaluator: str = ""
    notes: str = ""
    created_at: str = field(default_factory=lambda: to_iso(utc_now()))

    def to_dict(self) -> dict:
        return {"report_id": self.report_id, "run_id": self.run_id,
                "candidate_id": self.candidate_id, "metrics": dict(self.metrics),
                "decision": self.decision, "evaluator": self.evaluator,
                "notes": self.notes, "created_at": self.created_at}
