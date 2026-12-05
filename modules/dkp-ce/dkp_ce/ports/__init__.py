# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Порты (интерфейсы) DKP-CE — ТЗ §2: «сеть, Git, sandbox, ACE, storage, policy
и host через отдельные порты».

Домен и приложение зависят только от этих протоколов; инфраструктурные
адаптеры их реализуют. Импорт инфраструктуры из domain/application запрещён
(проверяется тестом архитектуры).
"""
from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, runtime_checkable

from dkp_ce.domain import (Contribution, Consent, Job, Review, Skill, TaskSpec,
                           AuditEvent)


# ---------------------------------------------------------------------------
# Storage — хранение агрегатов
# ---------------------------------------------------------------------------

class StorageError(Exception):
    """Ошибка хранилища: конфликт версии, сбой, не найдено."""


@runtime_checkable
class TaskRepository(Protocol):
    """Репозиторий задач. Оптимистическая блокировка по version."""

    def save_task(self, task: TaskSpec, expected_version: int) -> None: ...
    def get_task(self, task_id: str) -> Optional[TaskSpec]: ...
    def list_tasks(self) -> list[TaskSpec]: ...
    def delete_task(self, task_id: str) -> None: ...


@runtime_checkable
class ContributionRepository(Protocol):
    """Репозиторий вкладов."""

    def save_contribution(self, contrib: Contribution, expected_version: int) -> None: ...
    def get_contribution(self, contribution_id: str) -> Optional[Contribution]: ...
    def list_contributions(self, task_id: Optional[str] = None) -> list[Contribution]: ...
    def delete_contribution(self, contribution_id: str) -> None: ...


@runtime_checkable
class ConsentRepository(Protocol):
    def save_consent(self, consent: Consent) -> None: ...
    def get_consent(self, consent_id: str) -> Optional[Consent]: ...
    def list_consents(self, subject: Optional[str] = None) -> list[Consent]: ...


@runtime_checkable
class ReviewRepository(Protocol):
    def save_review(self, review: Review) -> None: ...
    def get_review(self, review_id: str) -> Optional[Review]: ...
    def list_reviews(self, contribution_id: Optional[str] = None) -> list[Review]: ...


@runtime_checkable
class SkillRepository(Protocol):
    def save_skill(self, skill: Skill) -> None: ...
    def get_skill(self, skill_id: str) -> Optional[Skill]: ...
    def list_skills(self) -> list[Skill]: ...
    def delete_skill(self, skill_id: str) -> None: ...


@runtime_checkable
class JobRepository(Protocol):
    def save_job(self, job: Job) -> None: ...
    def get_job(self, job_id: str) -> Optional[Job]: ...
    def list_jobs(self, limit: int = 50) -> list[Job]: ...


@runtime_checkable
class AuditRepository(Protocol):
    """Журнал аудита: append-only, цепочка integrity-хешей."""

    def append(self, event: AuditEvent) -> None: ...
    def tail(self, limit: int = 100) -> list[AuditEvent]: ...
    def verify_chain(self) -> bool: ...


@runtime_checkable
class SettingsStore(Protocol):
    """Ключ-значение настроек профиля (только примитивы)."""

    def get(self, key: str, default: Any = None) -> Any: ...
    def set(self, key: str, value: Any) -> None: ...
    def all(self) -> dict: ...
    def clear(self) -> None: ...


@runtime_checkable
class Storage(Protocol):
    """Составной порт хранилища. Реализация — SQLite (адаптер)."""

    tasks: TaskRepository
    contributions: ContributionRepository
    consents: ConsentRepository
    reviews: ReviewRepository
    skills: SkillRepository
    jobs: JobRepository
    audit: AuditRepository
    settings: SettingsStore

    def migrate(self) -> list[str]: ...
    def close(self) -> None: ...
    def export_all(self) -> dict: ...
    def import_all(self, data: dict, on_conflict: str = "skip") -> dict: ...
    def wipe(self) -> None: ...


# ---------------------------------------------------------------------------
# Git — реальный локальный Git
# ---------------------------------------------------------------------------

@dataclass
class GitWorktree:
    """Рабочая копия отдельной задачи: ветка, пин базового коммита."""
    worktree_id: str
    path: str                       # абсолютный путь рабочей копии
    branch: str
    base_commit: str


@dataclass
class GitDiff:
    """Diff рабочей копии относительно базового коммита."""
    base_commit: str
    files: list[dict] = field(default_factory=list)     # [{path, status, additions, deletions}]
    patch_text: str = ""


class GitPort(Protocol):
    """Локальный Git-адаптер: worktree, пин коммита, чистый diff, без записи в main."""

    def available(self) -> bool: ...
    def create_worktree(self, repo_path: str, branch: str, base_commit: str) -> GitWorktree: ...
    def remove_worktree(self, worktree: GitWorktree, force: bool = False) -> None: ...
    def diff(self, worktree: GitWorktree) -> GitDiff: ...
    def read_file(self, worktree: GitWorktree, rel_path: str, base: bool = False) -> str: ...
    def write_file(self, worktree: GitWorktree, rel_path: str, content: str) -> None: ...
    def apply_patch(self, worktree: GitWorktree, patch_text: str) -> None: ...
    def commit(self, worktree: GitWorktree, message: str) -> str: ...
    def verify_base(self, repo_path: str, base_commit: str) -> bool: ...


# ---------------------------------------------------------------------------
# Sandbox — изолированное исполнение тестов
# ---------------------------------------------------------------------------

@dataclass
class SandboxRunRequest:
    """Запуск тестов в песочнице: команды, workspace, бюджет, запрет сети."""
    worktree: GitWorktree
    commands: list[str] = field(default_factory=list)   # например ["python -m pytest -q"]
    budget_wall_seconds: int = 300
    budget_memory_mb: int = 512
    network_denied: bool = True
    env_allowlist: list[str] = field(default_factory=list)


@dataclass
class SandboxRunResult:
    """Результат изолированного запуска: артефакт-хеш, статус, вывод."""
    status: str                    # completed | failed | timeout | unavailable | cancelled
    exit_code: Optional[int] = None
    stdout_tail: str = ""          # только хвост вывода (ограничение размера)
    stderr_tail: str = ""
    artifact_hash: str = ""        # SHA-256 рабочего дерева после прогона
    duration_seconds: float = 0.0
    backend: str = ""
    report: dict = field(default_factory=dict)


class SandboxPort(Protocol):
    """Песочница: реально изолирует (сеть запрещена, секреты недоступны,
    ограниченные ресурсы, одноразовый workspace); определяет доступность
    бэкенда; subprocess без изоляции песочницей не считается."""

    def backend_name(self) -> str: ...
    def available(self) -> bool: ...
    def unavailable_reason(self) -> str: ...
    def run(self, request: SandboxRunRequest,
            on_cancel: Optional[Callable[[], bool]] = None) -> SandboxRunResult: ...


# ---------------------------------------------------------------------------
# ACE — Adaptive Compute Engine (контракт, ТЗ §6)
# ---------------------------------------------------------------------------

class ACEJobType:
    """Версионированные типы заданий ACE (ТЗ §6)."""
    DRAFT_SPEC = "draft_spec"
    EXPLAIN = "explain"
    SPLIT_TASK = "split_task"
    PROPOSE_PATCH = "propose_patch"
    PROPOSE_TESTS = "propose_tests"
    TRANSLATE = "translate"
    CANDIDATE_SKILL = "candidate_skill"

    ALL = (DRAFT_SPEC, EXPLAIN, SPLIT_TASK, PROPOSE_PATCH, PROPOSE_TESTS,
           TRANSLATE, CANDIDATE_SKILL)


@dataclass
class ACEJobRequest:
    """Задание ACE: тип, ввод, scope (пути/сеть/инструменты/срок), бюджет."""
    job_type: str
    payload: dict = field(default_factory=dict)   # типизированный по job_type
    allowed_workspace_paths: list[str] = field(default_factory=list)
    network: bool = False                          # по умолчанию запрещено
    allowed_tools: list[str] = field(default_factory=list)
    expiry_seconds: int = 600
    budget: dict = field(default_factory=dict)    # wall/mem/cpu/disk (где enforced)


@dataclass
class ACEJobStatus:
    job_id: str
    status: str                    # pending | running | completed | failed | cancelled | rejected
    message: str = ""
    progress: float = 0.0


@dataclass
class ACEJobResult:
    """Результат ACE: предлагаемые артефакты + provenance, БЕЗ права применять."""
    job_id: str
    status: str
    artifacts: list[dict] = field(default_factory=list)  # [{kind, path?, content?, hash}]
    provenance: dict = field(default_factory=dict)      # provider, model, deterministic
    message: str = ""


class ACEProvider(Protocol):
    """Порт провайдера ACE: capabilities/submit/status/cancel/result.

    Реализации: NullACEProvider (честная недоступность), ManualACEProvider
    (ручные формы/импорт патча), HTTPACEProvider (настраиваемый реальный
    провайдер, если он существует; без встроенных ключей и авто-fallback).
    """

    def capabilities(self) -> dict: ...
    def submit(self, request: ACEJobRequest) -> str: ...
    def status(self, job_id: str) -> ACEJobStatus: ...
    def cancel(self, job_id: str) -> bool: ...
    def result(self, job_id: str) -> ACEJobResult: ...


# ---------------------------------------------------------------------------
# Hub — сетевой клиент Community Hub
# ---------------------------------------------------------------------------

@dataclass
class OutboxItem:
    """Элемент офлайн-очереди: payload + ключ идемпотентности + статус."""
    item_id: str
    operation: str                  # publish_task | submit_contribution | ...
    payload: dict = field(default_factory=dict)
    idempotency_key: str = ""
    state: str = "pending"          # pending | confirmed | sent | done | failed | conflict
    preview_acknowledged: bool = False
    created_at: str = ""
    last_error: str = ""
    attempts: int = 0


class HubClient(Protocol):
    """Сетевой клиент Hub. Все операции — только после явного разрешения."""

    def health(self) -> dict: ...
    def search_tasks(self, query: dict, page: int = 1, page_size: int = 20) -> dict: ...
    def get_task(self, task_id: str) -> dict: ...
    def publish_task(self, task: dict, idempotency_key: str) -> dict: ...
    def submit_contribution(self, contribution: dict, idempotency_key: str) -> dict: ...
    def get_contribution(self, contribution_id: str) -> dict: ...
    def submit_review(self, review: dict, idempotency_key: str) -> dict: ...
    def list_discussions(self, task_id: Optional[str] = None) -> dict: ...
    def post_discussion(self, body: dict, idempotency_key: str) -> dict: ...
    def submit_report(self, report: dict, idempotency_key: str) -> dict: ...
    def list_skills(self) -> dict: ...
    def get_skill(self, skill_id: str) -> dict: ...
    def pull_feed(self, since: str) -> dict: ...


# ---------------------------------------------------------------------------
# Host — интеграция с DKP-OS (для Claude)
# ---------------------------------------------------------------------------

@dataclass
class HostContext:
    """Контекст хоста: то, что предоставляет DKP-OS встраиваемому CE (ТЗ §10).

    CE не создаёт QApplication и не владеет event loop; хост даёт parent,
    locale, тему, сервисные порты, пути, реестр команд и lifecycle shutdown.
    """
    parent: Any = None                       # QWidget-родитель (или None)
    locale: str = "ru"                        # ru | en | he
    theme: str = "light"                     # light | dark
    user_data_path: str = ""                 # изолированный профиль CE
    command_registry: Any = None              # реестр команд хоста (если есть)
    event_bus: Any = None                    # шина событий хоста (если есть)
    shutdown_hook: Optional[Callable[[], None]] = None   # куда зарегистрировать остановку CE
    register_command: Optional[Callable[[str, str, Callable], None]] = None


class HostPort(Protocol):
    """Порт хост-интеграции: фабрика встраиваемого виджета."""

    def create_embedded_widget(self, host: HostContext) -> Any: ...
    def propose_commands(self) -> list[dict]: ...
    def shutdown(self) -> None: ...
