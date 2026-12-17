# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контекст приложения DKP-CE: явный DI всех портов (ТЗ §2).

Создаётся один раз на профиль (standalone или embedded). Не глобальный
singleton: передаётся явно в фабрики UI и сервисы. Все длительные операции —
через JobRunner (отменяемые), вне UI-потока их выполняет UI-обёртка.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Optional

from dkp_ce.adapters.ace import (ACEProviderRouter, HTTPACEProvider,
                                 ManualACEProvider, NullACEProvider)
from dkp_ce.adapters.git_adapter import LocalGitAdapter
from dkp_ce.adapters.hub_http import HubHTTPClient, NullHubClient
from dkp_ce.adapters.sandbox import SandboxService
from dkp_ce.domain import EventBus, DomainEvent
from dkp_ce.domain.errors import DomainErrorCode, Error
from dkp_ce.domain.model import (Job, JobBudget, JobStatus, new_id, to_iso, utc_now)
from dkp_ce.policy.gate import Actor, PolicyGate
from dkp_ce.storage.sqlite_storage import SQLiteStorage, open_storage

APP_NAME = "DKP-CE"
APP_VERSION = "0.2.0"
DEFAULT_PROFILE_SUBDIR = ".dkp-ce"


def default_profile_dir() -> str:
    """Изолированный профиль CE (не настройки и не БД хост-ОС, ТЗ §10)."""
    override = os.environ.get("DKP_CE_PROFILE_DIR")
    if override:
        return override
    home = os.path.expanduser("~")
    return os.path.join(home, DEFAULT_PROFILE_SUBDIR)


@dataclass
class AppContext:
    """Все порты приложения в одном объекте (явная сборка, без singleton)."""
    profile_dir: str
    storage: SQLiteStorage
    policy: PolicyGate
    events: EventBus
    git: LocalGitAdapter
    sandbox: SandboxService
    ace: ACEProviderRouter
    hub: object                      # HubHTTPClient | NullHubClient
    host_repos: dict = field(default_factory=dict)   # repo_id -> путь локального репозитория
    # DKP OS (CE-F06, CE-P08): порт секретов хоста (``get``/``set``; только ключи CE). Если он выдан, токен Hub
    # хранится в хранилище секретов DKP OS, а не в профиле (SQLite)
    secrets: object = None
    # DKP OS (D-083): подпись пакета навыка ключом модуля в службе signing; None — подписи нет
    package_signer: object = None
    # DKP OS (S-25 §9): исполнитель фоновых операций — общий планировщик задач DKP OS (``submit``/``cancel``/
    # ``wait``); None — собственный пул потоков экрана (автономный CE)
    background: object = None

    # -- токен Hub --------------------------------------------------------------

    def hub_token(self) -> str:
        """Сохранённый токен входа в Hub. Хранилище DKP OS в неизвестном состоянии — ошибка хоста, а не «нет
        токена»."""
        if self.secrets is not None:
            return self.secrets.get("hub_token") or ""
        return str(self.storage.settings.get("hub_token", "") or "")

    def save_hub_token(self, token: str) -> None:
        if self.secrets is not None:
            self.secrets.set("hub_token", token)
            self.storage.settings.delete("hub_token")
        else:
            self.storage.settings.set("hub_token", token)

    def migrate_hub_token(self) -> bool:
        """Перенести токен из профиля в хранилище секретов DKP OS; из профиля он удаляется только после
        проверки чтением."""
        old = self.storage.settings.get("hub_token") if self.secrets is not None else None
        if not old:
            return False
        self.secrets.set("hub_token", old)
        if self.secrets.get("hub_token") != old:
            return False
        self.storage.settings.delete("hub_token")
        return True

    # -- пользователь ---------------------------------------------------------

    @property
    def local_subject(self) -> str:
        """Локальный субъект (приватный id профиля; без аккаунта)."""
        subject = self.storage.settings.get("local_subject")
        if not subject:
            subject = f"local-{new_id()[:8]}"
            self.storage.settings.set("local_subject", subject)
        return subject

    @property
    def network_enabled(self) -> bool:
        """Сеть включается только явным действием пользователя (выключена по умолчанию)."""
        return bool(self.storage.settings.get("network_enabled", False))

    @property
    def community_enabled(self) -> bool:
        """Участие в community выключено по умолчанию (ТЗ §3)."""
        return bool(self.storage.settings.get("community_enabled", False))

    @property
    def language(self) -> str:
        return str(self.storage.settings.get("language", "ru"))

    @property
    def theme(self) -> str:
        return str(self.storage.settings.get("theme", "light"))

    def actor(self) -> Actor:
        """Актор Policy Gate для локального пользователя (с учётом сети)."""
        return Actor.local_user(network_enabled=self.network_enabled)

    # -- задания (Job, отменяемые) ---------------------------------------------

    def new_job(self, job_type: str, budget: Optional[dict] = None) -> Job:
        job = Job(job_id=new_id(), job_type=job_type,
                  budget=JobBudget(**(budget or {})))
        self.storage.jobs.save_job(job)
        self.events.publish(DomainEvent(
            "job.started", {"job_id": job.job_id, "job_type": job_type}))
        return job

    def finish_job(self, job: Job, status: JobStatus, result_ref: str = "",
                   error_code: str = "") -> Job:
        job.status = status
        job.result_ref = result_ref
        job.error_code = error_code
        job.started_at = job.started_at or to_iso(utc_now())
        job.finished_at = to_iso(utc_now())
        self.storage.jobs.save_job(job)
        self.events.publish(DomainEvent(
            "job.finished" if status != JobStatus.CANCELLED else "job.cancelled",
            {"job_id": job.job_id, "status": status.value}))
        return job


def build_context(profile_dir: Optional[str] = None,
                  http_ace_url: Optional[str] = None,
                  http_ace_token: Optional[str] = None,
                  hub_url: Optional[str] = None,
                  hub_token: Optional[str] = None) -> AppContext:
    """Собрать контекст приложения со стандартными адаптерами.

    HTTP-провайдер ACE и URL Hub задаются явно (настройкой пользователя);
    по умолчанию — null (честная недоступность без выдуманных данных).
    """
    profile = profile_dir or default_profile_dir()
    os.makedirs(profile, exist_ok=True)
    storage = open_storage(profile)

    from dkp_ce.storage.sqlite_storage import AuditRepo
    gate = PolicyGate(_load_default_policy_document(), audit=storage.audit)

    manual = ManualACEProvider()
    http_ace = None
    if http_ace_url:
        http_ace = HTTPACEProvider(http_ace_url, token=http_ace_token or "")
    ace = ACEProviderRouter(http_provider=http_ace,
                            manual_provider=manual if not http_ace else None)

    if hub_url and os.environ.get("DKP_CE_NETWORK") != "0":
        hub: object = HubHTTPClient(hub_url, token=hub_token or "")
    else:
        hub = NullHubClient()

    ctx = AppContext(
        profile_dir=profile,
        storage=storage,
        policy=gate,
        events=EventBus(),
        git=LocalGitAdapter(),
        sandbox=_dkp_os_sandbox(profile),
        ace=ace,
        hub=hub,
    )
    # network в настройках выключен по умолчанию; hub-клиент Null, пока сеть не включена
    if ctx.network_enabled and hub_url:
        ctx.hub = HubHTTPClient(hub_url, token=hub_token or "")
    return ctx


def _dkp_os_sandbox(profile: str) -> SandboxService:
    """DKP OS (S-25 §7.3): песочница CE — Sandbox Manager DKP OS (уровень «изолированная среда»); проверка
    возможностей ленивая — при первом обращении к ``available()`` или запуске."""
    from dkp_ce.adapters.host_dkp_os import DkpOsSandbox, standalone_sandbox_port
    return SandboxService(backends=[DkpOsSandbox(standalone_sandbox_port(profile))])


def _load_default_policy_document() -> dict:
    policy_path = os.path.join(os.path.dirname(__file__), "..", "policy",
                               "policy_default.json")
    with open(os.path.abspath(policy_path), "r", encoding="utf-8") as fh:
        return json.load(fh)


def shutdown_context(ctx: AppContext) -> None:
    """Чистое завершение: закрыть хранилище (host вызывает при shutdown)."""
    ctx.storage.close()
