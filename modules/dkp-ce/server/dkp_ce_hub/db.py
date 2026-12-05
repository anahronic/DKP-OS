# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Модели БД Hub (SQLAlchemy 2.0; SQLite для demo, PostgreSQL для многопользовательского
deployment — через DKP_CE_HUB_DB_URL, docker-compose поставляет PostgreSQL).

Хаб — отдельный сервис: свои таблицы, своя аудит-цепочка, без доступа к
локальным профилям клиентов. Пароли — только scrypt-хеши; токены не хранятся
в открытом виде; JWT — короткоживущие.
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from sqlalchemy import (JSON, Boolean, DateTime, ForeignKey, Integer, String,
                        Text, create_engine)
from sqlalchemy.orm import (DeclarativeBase, Mapped, mapped_column,
                            relationship, sessionmaker)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    """Пользователь Hub. Локальная dev-идентичность; production — OIDC."""
    __tablename__ = "hub_users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(256), default="")
    display_name: Mapped[str] = mapped_column(String(64), default="")
    roles: Mapped[list] = mapped_column(JSON, default=list)   # user/reviewer/moderator/admin
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def is_reviewer(self) -> bool:
        return "reviewer" in (self.roles or []) or "admin" in (self.roles or [])

    @property
    def is_moderator(self) -> bool:
        return "moderator" in (self.roles or []) or "admin" in (self.roles or [])

    @property
    def is_admin(self) -> bool:
        return "admin" in (self.roles or [])


class HubTask(Base):
    """Опубликованная задача каталога (публичная проекция TaskSpec)."""
    __tablename__ = "hub_tasks"
    task_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    module: Mapped[str] = mapped_column(String(64), index=True)
    base_commit: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    objective: Mapped[str] = mapped_column(Text)
    acceptance: Mapped[list] = mapped_column(JSON, default=list)
    risk_class: Mapped[str] = mapped_column(String(16), default="low")
    prerequisites: Mapped[list] = mapped_column(JSON, default=list)
    license: Mapped[str] = mapped_column(String(40), default="AGPL-3.0-or-later")
    language: Mapped[str] = mapped_column(String(8), default="ru")
    claimed_skills: Mapped[list] = mapped_column(JSON, default=list)
    estimated_minutes: Mapped[int] = mapped_column(Integer, default=30)
    contribution_type: Mapped[str] = mapped_column(String(32), default="code_patch")
    version: Mapped[int] = mapped_column(Integer, default=1)
    author_id: Mapped[str | None] = mapped_column(ForeignKey("hub_users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now,
                                                 onupdate=utc_now)


class HubContribution(Base):
    """Отправленный вклад. Состояние меняет только сервер по доказательствам."""
    __tablename__ = "hub_contributions"
    contribution_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("hub_tasks.task_id"),
                                         index=True)
    author_id: Mapped[str] = mapped_column(String(36), ForeignKey("hub_users.id"))
    author_alias: Mapped[str | None] = mapped_column(String(64), nullable=True)
    roles: Mapped[list] = mapped_column(JSON, default=list)
    consent_ref: Mapped[str | None] = mapped_column(String(36), nullable=True)
    artifact_hash: Mapped[str] = mapped_column(String(64))
    artifact: Mapped[dict] = mapped_column(JSON, default=dict)   # публичная проекция
    test_evidence: Mapped[list] = mapped_column(JSON, default=list)
    model_provenance: Mapped[list] = mapped_column(JSON, default=list)
    state: Mapped[str] = mapped_column(String(24), default="submitted", index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now,
                                                 onupdate=utc_now)
    task: Mapped[HubTask] = relationship()
    reviews: Mapped[list["HubReview"]] = relationship(back_populates="contribution")


class HubReview(Base):
    """Ревью на Hub. Самопроверка запрещена на уровне API."""
    __tablename__ = "hub_reviews"
    review_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    contribution_id: Mapped[str] = mapped_column(String(36),
                                                ForeignKey("hub_contributions.contribution_id"),
                                                index=True)
    reviewer_id: Mapped[str] = mapped_column(String(36), ForeignKey("hub_users.id"))
    decision: Mapped[str] = mapped_column(String(24))
    reasons: Mapped[str] = mapped_column(Text)
    artifact_digest: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    contribution: Mapped[HubContribution] = relationship(back_populates="reviews")


class Discussion(Base):
    """Обсуждение задачи. Модерация — людьми (модераторы)."""
    __tablename__ = "hub_discussions"
    post_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    task_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    contribution_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    author_id: Mapped[str] = mapped_column(String(36), ForeignKey("hub_users.id"))
    body: Mapped[str] = mapped_column(Text)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class Report(Base):
    """Жалоба: рассматривает модератор-человек.

    v0.2.0: снимок целевого объекта (target_snapshot) — модератор видит
    содержание жалобы без перехода к живым данным (цель могла быть скрыта).
    """
    __tablename__ = "hub_reports"
    report_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    reporter_id: Mapped[str] = mapped_column(String(36), ForeignKey("hub_users.id"))
    target_type: Mapped[str] = mapped_column(String(24))   # contribution|discussion|skill
    target_id: Mapped[str] = mapped_column(String(36))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="open", index=True)
    resolution: Mapped[str] = mapped_column(Text, default="")
    resolved_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    target_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class HubSkill(Base):
    """Карточка навыка на Hub: source, tests, consent, статус подписи.

    v0.2.0 (обмен навыками между экземплярами): метаданные, теги,
    совместимость версий, зависимости, lineage (supersedes — предыдущая
    версия того же навыка) и автор для уведомлений.
    """
    __tablename__ = "hub_skills"
    skill_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_contribution_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    applicability: Mapped[str] = mapped_column(Text)
    tests_ref: Mapped[str] = mapped_column(Text)
    license: Mapped[str] = mapped_column(String(40), default="AGPL-3.0-or-later")
    consent_ref: Mapped[str] = mapped_column(String(36))
    signature_status: Mapped[str] = mapped_column(String(16), default="unsigned")
    state: Mapped[str] = mapped_column(String(16), default="active")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict,
                                                name="metadata_json")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    compatibility: Mapped[dict] = mapped_column(JSON, default=dict)
    dependencies: Mapped[list] = mapped_column(JSON, default=list)
    supersedes: Mapped[str | None] = mapped_column(String(36), nullable=True)
    author_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class HubNotification(Base):
    """Уведомление пользователя о состоянии вклада/ревью/модерации/навыка.

    Создаётся только сервером на реальные события; прочитанность —
    пользовательская (read_at). Никаких рассылок/промо-каналов нет.
    """
    __tablename__ = "hub_notifications"
    notification_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("hub_users.id"),
                                        index=True)
    kind: Mapped[str] = mapped_column(String(48))   # contribution_state_changed|...
    entity_type: Mapped[str] = mapped_column(String(24))
    entity_id: Mapped[str] = mapped_column(String(36))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),
                                                     nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 default=utc_now)


class IdempotencyRecord(Base):
    """Идемпотентность мутаций: ключ -> сохранённый результат."""
    __tablename__ = "hub_idempotency"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    endpoint: Mapped[str] = mapped_column(String(128))
    status_code: Mapped[int] = mapped_column(Integer)
    response: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class HubAudit(Base):
    """Аудит Hub: actor/operation/resource/decision + версия политики."""
    __tablename__ = "hub_audit"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(64))
    operation: Mapped[str] = mapped_column(String(64))
    resource: Mapped[str] = mapped_column(String(128))
    decision: Mapped[str] = mapped_column(String(16))
    policy_version: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class SyncEvent(Base):
    """Лента изменений для клиентов (change feed)."""
    __tablename__ = "hub_sync_events"
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32))          # task|contribution|skill
    entity_id: Mapped[str] = mapped_column(String(36), index=True)
    action: Mapped[str] = mapped_column(String(16))       # created|updated|state_changed
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


def make_engine(db_url: str | None = None):
    url = db_url or os.environ.get("DKP_CE_HUB_DB_URL", "sqlite:///" + default_hub_path())
    if "sqlite" in url and (":memory:" in url or "mode=memory" in url):
        # один общий пул для in-memory: таблицы видны всем подключениям (тесты)
        from sqlalchemy.pool import StaticPool
        return create_engine(url, connect_args={"check_same_thread": False},
                             poolclass=StaticPool)
    return create_engine(url, pool_pre_ping=True)


def default_hub_path() -> str:
    base = os.environ.get("DKP_CE_HUB_DATA_DIR", os.path.join(os.path.expanduser("~"),
                                                              ".dkp-ce-hub"))
    os.makedirs(base, exist_ok=True)
    return os.path.join(base, "hub.sqlite")


def make_session_factory(engine) -> sessionmaker:
    return sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def session_scope(factory):
    """Транзакционная сессия: commit при успехе, rollback при ошибке."""
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
