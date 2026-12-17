# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Community Hub — отдельный FastAPI-сервис (ТЗ §7).

Запуск: ``uvicorn dkp_ce_hub.app:create_app --factory`` (при установленном
extra ``server``). OpenAPI — ``/docs``. Это реальный сервис, а не mock:
SQLite (demo) или PostgreSQL (deployment, docker-compose).

Обеспечивается:
* идемпотентность мутаций (Idempotency-Key);
* rate limit (скользящее окно, одинаковые лимиты для всех — без скрытых
  профилей);
* пагинация с верхним пределом page_size;
* optimistic concurrency (If-Match по version);
* аудит каждой привилегированной операции + версия политики;
* самопроверка запрещена; критические изменения — два независимых ревью;
* MERGED/RELEASED — только по внешним проверенным доказательствам;
* анонимное чтение — только если оператор включил флагом;
* никакого исполнения кода на сервере.
"""
from __future__ import annotations

import json
import os
import time
from typing import Optional

from fastapi import (Depends, FastAPI, Header, HTTPException, Query, Request,
                     Response, status)
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .auth import (check_production_guard, current_user, decode_jwt,
                   hash_password, make_jwt, optional_user, require_roles,
                   verify_password)
from .backup import backup_to_file, restore_from_file, verify_backup_file
from .db import (Base, Discussion, HubAudit, HubContribution, HubNotification,
                 HubReview, HubSkill, HubTask, IdempotencyRecord, Report,
                 SyncEvent, User, make_engine, make_session_factory,
                 session_scope, utc_now)
from .migrations import LATEST_SCHEMA_VERSION, apply_migrations

HUB_VERSION = "0.2.0"
POLICY_VERSION = os.environ.get("DKP_CE_HUB_POLICY_VERSION", "ce-1.0.0")
MAX_PAGE_SIZE = 100
RATE_LIMITS = {  # окно 60 с: (запросов, окно)
    "default": (120, 60),
    "mutation": (30, 60),
    "auth": (10, 60),
}


# ---------------------------------------------------------------------------
# Rate limit + идемпотентность (внутренние утилиты)
# ---------------------------------------------------------------------------

class RateLimiter:
    """Скользящее окно в памяти. Для production — Redis (документировано)."""

    def __init__(self):
        self._hits: dict[tuple[str, str], list[float]] = {}

    def check(self, key: tuple[str, str], limit: int, window: int) -> None:
        now = time.monotonic()
        bucket = self._hits.setdefault(key, [])
        bucket[:] = [t for t in bucket if now - t < window]
        if len(bucket) >= limit:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                                "Превышен лимит запросов; повторите позже")
        bucket.append(now)


def audit(app: FastAPI, actor: str, operation: str, resource: str,
          decision: str = "executed") -> None:
    with session_scope(app.state.session_factory) as session:
        session.add(HubAudit(actor=actor, operation=operation, resource=resource,
                             decision=decision, policy_version=POLICY_VERSION))


def sync_event(app: FastAPI, kind: str, entity_id: str, action: str,
               payload: dict) -> None:
    with session_scope(app.state.session_factory) as session:
        session.add(SyncEvent(kind=kind, entity_id=entity_id, action=action,
                              payload=payload))


def notify(app: FastAPI, user_id: Optional[str], kind: str, entity_type: str,
           entity_id: str, payload: dict | None = None) -> None:
    """Записать уведомление пользователю о состоянии его вклада.

    Только на реальные события (смена состояния вклада, ревью, решение
    модератора, состояние навыка, ответ в обсуждении). ``user_id=None`` —
    нет получателя (автор удалён) — не ошибка.
    """
    if not user_id:
        return
    with session_scope(app.state.session_factory) as session:
        session.add(HubNotification(
            notification_id=os.urandom(16).hex(), user_id=user_id, kind=kind,
            entity_type=entity_type, entity_id=entity_id,
            payload=payload or {}))


def idempotency_key(request: Request, user: Optional[User]) -> str:
    raw = request.headers.get("idempotency-key", "")
    if not raw or len(raw) > 128:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Требуется заголовок Idempotency-Key (до 128 символов)")
    uid = user.id if user else "anon"
    return f"{uid}:{raw}"


def run_idempotent(app: FastAPI, key: str, endpoint: str, fn, payload_fingerprint: str = ""):
    """Выполнить мутацию идемпотентно: повтор ключа возвращает сохранённый ответ.

    Повторное использование ключа с ДРУГИМ payload отклоняется (409) —
    защита от подмены содержимого под уже отработанный ключ.
    """
    with session_scope(app.state.session_factory) as session:
        existing = session.get(IdempotencyRecord, key)
        if existing is not None:
            if payload_fingerprint and existing.response.get("_fingerprint") \
                    not in (None, payload_fingerprint):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "Idempotency-Key уже использован с другим содержимым")
            body = {k: v for k, v in existing.response.items()
                    if k != "_fingerprint"}
            return existing.status_code, body
    status_code, response_body = fn()
    stored = dict(response_body)
    if payload_fingerprint:
        stored["_fingerprint"] = payload_fingerprint
    with session_scope(app.state.session_factory) as session:
        record = IdempotencyRecord(key=key, user_id=key.split(":", 1)[0],
                                   endpoint=endpoint, status_code=status_code,
                                   response=stored)
        session.merge(record)
    return status_code, response_body


def body_fingerprint(body) -> str:
    """Отпечаток payload для проверки повторного использования ключа."""
    import hashlib
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                      default=str).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Pydantic-модели API
# ---------------------------------------------------------------------------

class AuthRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=128)


class TaskIn(BaseModel):
    task_id: str = Field(default="", max_length=64)
    module: str = Field(max_length=64)
    base_commit: str = Field(pattern=r"^[0-9a-f]{7,40}$")
    title: str = Field(min_length=1, max_length=200)
    objective: str = Field(min_length=1, max_length=20000)
    acceptance: list[dict] = Field(default_factory=list)
    risk_class: str = Field(default="low", pattern=r"^(low|medium|critical)$")
    prerequisites: list[str] = Field(default_factory=list)
    license: str = Field(default="AGPL-3.0-or-later")
    language: str = Field(default="ru", pattern=r"^(ru|en|he)$")
    claimed_skills: list[str] = Field(default_factory=list)
    estimated_minutes: int = Field(default=30, ge=1, le=10000)
    contribution_type: str = Field(default="code_patch")


class ContributionIn(BaseModel):
    contribution_id: str = Field(default="", max_length=64)
    task_id: str = Field(max_length=64)
    author_alias: Optional[str] = Field(default=None, max_length=64)
    roles: list[str] = Field(default_factory=list)
    consent_ref: Optional[str] = Field(default=None, max_length=64)
    artifact_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    artifact: dict = Field(default_factory=dict)
    test_evidence: list[dict] = Field(default_factory=list)
    model_provenance: list[dict] = Field(default_factory=list)
    version: int = Field(default=1, ge=1)


class ReviewIn(BaseModel):
    contribution_id: str = Field(max_length=64)
    decision: str = Field(pattern=r"^(approved|changes_requested|rejected)$")
    reasons: str = Field(min_length=5, max_length=5000)
    artifact_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class DiscussionIn(BaseModel):
    task_id: Optional[str] = None
    contribution_id: Optional[str] = None
    parent_id: Optional[str] = None
    body: str = Field(min_length=1, max_length=8000)


class ReportIn(BaseModel):
    target_type: str = Field(pattern=r"^(contribution|discussion|skill)$")
    target_id: str = Field(max_length=64)
    reason: str = Field(min_length=5, max_length=4000)


class SkillIn(BaseModel):
    skill_id: str = Field(default="", max_length=64)
    source_contribution_id: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=200)
    applicability: str = Field(min_length=1, max_length=4000)
    tests_ref: str = Field(min_length=1, max_length=500)
    consent_ref: str = Field(min_length=1, max_length=64)
    payload: dict = Field(default_factory=dict)
    signature_status: str = Field(default="unsigned")


class PublishIn(BaseModel):
    """Внешнее проверенное доказательство merge/release от интегратора."""
    contribution_id: str
    kind: str = Field(pattern=r"^(pr_merged|commit_merged|release_published)$")
    ref: str = Field(min_length=1, max_length=500)
    verified_by: str = Field(min_length=1, max_length=120)


# ---------------------------------------------------------------------------
# Фабрика приложения
# ---------------------------------------------------------------------------

def create_app(db_url: str | None = None, allow_anonymous_read: bool | None = None) -> FastAPI:
    """Создать приложение Hub. ``uvicorn dkp_ce_hub.app:create_app --factory``."""
    check_production_guard()
    app = FastAPI(
        title="DKP-CE Community Hub",
        version=HUB_VERSION,
        description="Сервер коллективной разработки DKP-OS (Community Engine). "
                    "Мутации требуют аутентификации; анонимное чтение включается "
                    "оператором.",
    )
    engine = make_engine(db_url)
    Base.metadata.create_all(engine)
    # инкрементальные миграции для существующих установок (v0.1.0 → v0.2.0);
    # на свежей БД — no-op (create_all уже создал полную схему)
    apply_migrations(engine)
    app.state.session_factory = make_session_factory(engine)
    app.state.engine = engine
    app.state.rate_limiter = RateLimiter()
    if allow_anonymous_read is None:
        allow_anonymous_read = os.environ.get("DKP_CE_HUB_ANON_READ", "0") == "1"
    app.state.allow_anonymous_read = allow_anonymous_read
    app.add_middleware(CORSMiddleware, allow_origins=[], allow_methods=[],
                       allow_headers=[])  # CORS закрыт: браузерный API — отдельное решение

    # -- зависимость rate limit ----------------------------------------------
    def rate_limit(mutation: bool = False, auth_ep: bool = False):
        def _dep(request: Request):
            key_class = "auth" if auth_ep else ("mutation" if mutation else "default")
            limit, window = RATE_LIMITS[key_class]
            ip = request.client.host if request.client else "unknown"
            app.state.rate_limiter.check((key_class, ip), limit, window)
        return _dep

    # -- health/version -------------------------------------------------------
    @app.get("/api/v1/health", tags=["service"])
    def health():
        try:
            with session_scope(app.state.session_factory):
                pass
            db_status = "ok"
        except Exception:  # noqa: BLE001
            db_status = "error"
        return {"status": "healthy" if db_status == "ok" else "degraded",
                "db": db_status, "anonymous_read": app.state.allow_anonymous_read}

    @app.get("/api/v1/version", tags=["service"])
    def version_info():
        return {"hub_version": HUB_VERSION, "policy_version": POLICY_VERSION,
                "schema_version": LATEST_SCHEMA_VERSION}

    # -- auth (локальная dev-идентичность) --------------------------------------
    @app.post("/api/v1/auth/register", status_code=201, tags=["auth"],
              dependencies=[Depends(rate_limit(auth_ep=True))])
    def register(body: AuthRequest):
        if os.environ.get("DKP_CE_HUB_ENV", "development") == "production":
            raise HTTPException(status.HTTP_403_FORBIDDEN,
                                "Регистрация недоступна: production использует OIDC")
        with session_scope(app.state.session_factory) as session:
            existing = session.query(User).filter_by(username=body.username).first()
            if existing is not None:
                raise HTTPException(status.HTTP_409_CONFLICT, "Имя занято")
            user = User(id=os.urandom(16).hex(), username=body.username,
                        password_hash=hash_password(body.password),
                        display_name=body.username, roles=["user"])
            session.add(user)
            session.commit()
            token = make_jwt(user.id, user.username, user.roles)
            audit(app, f"hub_user:{body.username}", "auth.register",
                  f"user:{user.id}")
            return {"user_id": user.id, "access_token": token,
                    "token_type": "bearer"}

    @app.post("/api/v1/auth/login", tags=["auth"],
              dependencies=[Depends(rate_limit(auth_ep=True))])
    def login(body: AuthRequest):
        with session_scope(app.state.session_factory) as session:
            user = session.query(User).filter_by(username=body.username).first()
        if user is None or not verify_password(body.password, user.password_hash) \
                or not user.active or user.deleted_at is not None:
            # единый ответ: не раскрываем, существует ли пользователь
            audit(app, "anonymous", "auth.login", f"user:{body.username}", "deny")
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Неверные учётные данные")
        token = make_jwt(user.id, user.username, user.roles)
        audit(app, f"hub_user:{body.username}", "auth.login", f"user:{user.id}")
        return {"user_id": user.id, "access_token": token, "token_type": "bearer"}

    # -- tasks -------------------------------------------------------------------
    @app.get("/api/v1/tasks", tags=["tasks"])
    def list_tasks(q: str = Query("", max_length=500), page: int = Query(1, ge=1),
                   page_size: int = Query(20, ge=1, le=MAX_PAGE_SIZE),
                   module: str = Query("", max_length=64),
                   language: str = Query("", max_length=8),
                   risk_class: str = Query("", max_length=16),
                   _user: Optional[User] = Depends(optional_user)):
        if _user is None and not app.state.allow_anonymous_read:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                "Анонимное чтение отключено оператором")
        with session_scope(app.state.session_factory) as session:
            query = session.query(HubTask)
            if module:
                query = query.filter(HubTask.module == module)
            if language:
                query = query.filter(HubTask.language == language)
            if risk_class:
                query = query.filter(HubTask.risk_class == risk_class)
            if q:
                query = query.filter(HubTask.title.contains(q))
            total = query.count()
            rows = (query.order_by(HubTask.created_at.desc())
                    .offset((page - 1) * page_size).limit(page_size).all())
            return {"total": total, "page": page, "page_size": page_size,
                    "tasks": [_task_out(t) for t in rows]}

    @app.post("/api/v1/tasks", status_code=201, tags=["tasks"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def publish_task(body: dict, request: Request,
                     user: User = Depends(current_user),
                     idem: str = Header(alias="Idempotency-Key")):
        key = idempotency_key(request, user)

        def _do():
            with session_scope(app.state.session_factory) as session:
                existing = session.get(HubTask, body.get("task", {}).get("task_id", ""))
                if existing is not None:
                    return 200, {"task": _task_out(existing), "duplicate": True}
                task = HubTask(
                    task_id=body["task"]["task_id"], module=body["task"]["module"],
                    base_commit=body["task"]["base_commit"],
                    title=body["task"]["title"], objective=body["task"]["objective"],
                    acceptance=body["task"].get("acceptance", []),
                    risk_class=body["task"].get("risk_class", "low"),
                    prerequisites=body["task"].get("prerequisites", []),
                    license=body["task"].get("license", "AGPL-3.0-or-later"),
                    language=body["task"].get("language", "ru"),
                    claimed_skills=body["task"].get("claimed_skills", []),
                    estimated_minutes=body["task"].get("estimated_minutes", 30),
                    contribution_type=body["task"].get("contribution_type", "code_patch"),
                    author_id=user.id)
                session.add(task)
            audit(app, f"hub_user:{user.username}", "task.publish",
                  f"task:{task.task_id}")
            sync_event(app, "task", task.task_id, "created", {"title": task.title})
            return 201, {"task": _task_out(task)}

        status_code, payload = run_idempotent(app, key, "publish_task", _do,
                                            body_fingerprint(body))
        return Response(content=json.dumps(payload, ensure_ascii=False,
                                                          default=str),
                        status_code=status_code, media_type="application/json")

    @app.get("/api/v1/tasks/{task_id}", tags=["tasks"])
    def get_task(task_id: str, _user: Optional[User] = Depends(optional_user)):
        if _user is None and not app.state.allow_anonymous_read:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                "Анонимное чтение отключено оператором")
        with session_scope(app.state.session_factory) as session:
            task = session.get(HubTask, task_id)
        if task is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
        return _task_out(task)

    # -- contributions ---------------------------------------------------------------
    @app.post("/api/v1/contributions", status_code=201, tags=["contributions"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def submit_contribution(body: dict, request: Request,
                            user: User = Depends(current_user),
                            idem: str = Header(alias="Idempotency-Key")):
        key = idempotency_key(request, user)
        data = body.get("contribution", {})

        def _do():
            with session_scope(app.state.session_factory) as session:
                task = session.get(HubTask, data.get("task_id", ""))
                if task is None:
                    return 404, {"error": "task_not_found",
                                 "message": "Задача не найдена"}
                existing = session.get(HubContribution,
                                        data.get("contribution_id", ""))
                if existing is not None:
                    if existing.author_id != user.id:
                        return 403, {"error": "forbidden",
                                     "message": "Вклад принадлежит другому автору"}
                    # повторная отправка новой версии — optimistic concurrency
                    if data.get("version", 1) <= existing.version:
                        return 409, {"error": "version_conflict",
                                     "message": f"Ожидалась версия > {existing.version}",
                                     "server_version": existing.version}
                    existing.artifact = data.get("artifact", existing.artifact)
                    existing.artifact_hash = data["artifact_hash"]
                    existing.test_evidence = data.get("test_evidence",
                                                      existing.test_evidence)
                    existing.model_provenance = data.get("model_provenance",
                                                         existing.model_provenance)
                    existing.roles = data.get("roles", existing.roles)
                    existing.state = "submitted"
                    existing.version += 1
                    session.add(existing)
                else:
                    contrib = HubContribution(
                        contribution_id=data["contribution_id"], task_id=data["task_id"],
                        author_id=user.id, author_alias=data.get("author_alias"),
                        roles=data.get("roles", []), consent_ref=data.get("consent_ref"),
                        artifact_hash=data["artifact_hash"],
                        artifact=data.get("artifact", {}),
                        test_evidence=data.get("test_evidence", []),
                        model_provenance=data.get("model_provenance", []))
                    session.add(contrib)
            # после commit: применены значения по умолчанию (state/version)
            with session_scope(app.state.session_factory) as session:
                saved = session.get(HubContribution, data["contribution_id"])
                out = _contrib_out(saved)
            audit(app, f"hub_user:{user.username}", "contribution.submit",
                  f"contribution:{data.get('contribution_id', '')}")
            sync_event(app, "contribution", data["contribution_id"], "created", {})
            notify(app, user.id, "contribution_submitted", "contribution",
                   data["contribution_id"],
                   {"state": out.get("state", "submitted"),
                    "version": out.get("version", 1),
                    "title": (task.title if task else "")[:200]})
            return 201, {"contribution": out}

        status_code, payload = run_idempotent(app, key, "submit_contribution", _do,
                                            body_fingerprint(data))
        return Response(content=json.dumps(payload, ensure_ascii=False,
                                                          default=str),
                        status_code=status_code, media_type="application/json")

    @app.get("/api/v1/contributions", tags=["contributions"])
    def list_contributions(task_id: str = Query("", max_length=64),
                           state: str = Query("", max_length=24),
                           mine: bool = False,
                           page: int = Query(1, ge=1),
                           page_size: int = Query(20, ge=1, le=MAX_PAGE_SIZE),
                           user: Optional[User] = Depends(optional_user)):
        """Список вкладов с фильтрами: задача, состояние, только свои.

        ``mine=1`` требует аутентификации; публичный список — только при
        включённом анонимном чтении (и без приватных author_id)."""
        if user is None and not app.state.allow_anonymous_read:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                "Анонимное чтение отключено оператором")
        if mine and user is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "mine требует входа")
        with session_scope(app.state.session_factory) as session:
            query = session.query(HubContribution)
            if task_id:
                query = query.filter_by(task_id=task_id)
            if state:
                query = query.filter_by(state=state)
            if mine:
                query = query.filter_by(author_id=user.id)
            total = query.count()
            rows = (query.order_by(HubContribution.created_at.desc())
                    .offset((page - 1) * page_size).limit(page_size).all())
            return {"total": total, "page": page, "page_size": page_size,
                    "contributions": [_contrib_out(c) for c in rows]}

    @app.get("/api/v1/contributions/{contribution_id}", tags=["contributions"])
    def get_contribution(contribution_id: str,
                         _user: Optional[User] = Depends(optional_user)):
        if _user is None and not app.state.allow_anonymous_read:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                "Анонимное чтение отключено оператором")
        with session_scope(app.state.session_factory) as session:
            contrib = session.get(HubContribution, contribution_id)
        if contrib is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Вклад не найден")
        return _contrib_out(contrib)

    # -- reviews ---------------------------------------------------------------------
    @app.post("/api/v1/reviews", status_code=201, tags=["reviews"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def submit_review(body: dict, request: Request,
                      user: User = Depends(current_user),
                      idem: str = Header(alias="Idempotency-Key")):
        """Решение ревьюера. Тело — ``{"review": {...}}`` (формат v0.2.0);
        плоская форма (v0.1.0) тоже принимается."""
        require_roles(user, ("reviewer", "admin"))
        raw = body.get("review") if isinstance(body.get("review"), dict) else body
        try:
            review_in = ReviewIn(**raw)
        except Exception as exc:  # noqa: BLE001 — pydantic-валидация
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                f"Некорректное ревью: {exc}") from exc
        key = idempotency_key(request, user)

        def _do():
            with session_scope(app.state.session_factory) as session:
                contrib = session.get(HubContribution, review_in.contribution_id)
                if contrib is None:
                    return 404, {"error": "not_found", "message": "Вклад не найден"}
                if contrib.author_id == user.id:
                    # самопроверка запрещена на сервере (ТЗ §4)
                    audit(app, f"hub_user:{user.username}", "review.self_forbidden",
                          f"contribution:{contrib.contribution_id}", "deny")
                    return 403, {"error": "self_review_forbidden",
                                 "message": "Автор не может ревьюить свой вклад"}
                if contrib.state != "submitted":
                    return 409, {"error": "invalid_state",
                                 "message": f"Вклад в состоянии {contrib.state}"}
                if review_in.artifact_digest != contrib.artifact_hash:
                    return 409, {"error": "digest_mismatch",
                                 "message": "Артефакт изменился — ревью устарело"}
                # считаем ранее записанные ревью ДО добавления нового
                # (autoflush иначе включит новое ревью в коллекцию дважды)
                prior_approvals = sum(
                    1 for r in contrib.reviews
                    if r.decision == "approved"
                    and r.artifact_digest == contrib.artifact_hash)
                review = HubReview(review_id=os.urandom(16).hex(),
                                   contribution_id=review_in.contribution_id,
                                   reviewer_id=user.id, decision=review_in.decision,
                                   reasons=review_in.reasons,
                                   artifact_digest=review_in.artifact_digest,
                                   policy_version=POLICY_VERSION)
                session.add(review)
                task = session.get(HubTask, contrib.task_id)
                if review_in.decision == "approved":
                    needed = 2 if task and task.risk_class == "critical" else 1
                    if prior_approvals + 1 >= needed:
                        contrib.state = "reviewed"
                elif review_in.decision == "changes_requested":
                    contrib.state = "needs_changes"
                elif review_in.decision == "rejected":
                    contrib.state = "rejected"
                session.add(contrib)
            audit(app, f"hub_user:{user.username}", "review.decide",
                  f"contribution:{review_in.contribution_id}")
            sync_event(app, "contribution", review_in.contribution_id, "state_changed",
                       {"state": "review_recorded"})
            notify(app, contrib.author_id, "review_recorded", "contribution",
                   review_in.contribution_id,
                   {"decision": review_in.decision, "state": contrib.state,
                    "reviewer": user.username,
                    "reasons": review_in.reasons[:500]})
            return 201, {"review_id": review.review_id,
                         "contribution_state": contrib.state}

        status_code, payload = run_idempotent(app, key, "submit_review", _do,
                                            body_fingerprint(body))
        return Response(content=json.dumps(payload, ensure_ascii=False,
                                                      default=str),
                        status_code=status_code, media_type="application/json")

    @app.get("/api/v1/reviews/{contribution_id}", tags=["reviews"])
    def list_reviews(contribution_id: str, user: User = Depends(current_user)):
        with session_scope(app.state.session_factory) as session:
            contrib = session.get(HubContribution, contribution_id)
            if contrib is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Вклад не найден")
            reviews = (session.query(HubReview)
                       .filter_by(contribution_id=contribution_id).all())
        return {"reviews": [{"review_id": r.review_id, "reviewer_id": r.reviewer_id,
                             "decision": r.decision, "reasons": r.reasons,
                             "artifact_digest": r.artifact_digest,
                             "policy_version": r.policy_version} for r in reviews]}

    # -- внешний merge/release (интегратор, по доказательствам) -------------------------
    @app.post("/api/v1/contributions/{contribution_id}/external-evidence",
              tags=["contributions"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def external_evidence(contribution_id: str, body: PublishIn,
                          user: User = Depends(current_user)):
        require_roles(user, ("admin",))
        with session_scope(app.state.session_factory) as session:
            contrib = session.get(HubContribution, contribution_id)
            if contrib is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Вклад не найден")
            if body.kind == "pr_merged" and contrib.state != "reviewed":
                raise HTTPException(status.HTTP_409_CONFLICT,
                                    "MERGED только из REVIEWED")
            if body.kind == "release_published" and contrib.state != "merged":
                raise HTTPException(status.HTTP_409_CONFLICT,
                                    "RELEASED только из MERGED")
            contrib.artifact = dict(contrib.artifact or {})
            contrib.artifact["external_evidence"] = {
                "kind": body.kind, "ref": body.ref, "verified_by": body.verified_by}
            contrib.state = "merged" if body.kind in ("pr_merged", "commit_merged") \
                else "released"
            session.add(contrib)
        audit(app, f"hub_user:{user.username}", f"contribution.{body.kind}",
              f"contribution:{contribution_id}")
        sync_event(app, "contribution", contribution_id, "state_changed",
                   {"state": contrib.state})
        notify(app, contrib.author_id, "contribution_state_changed",
               "contribution", contribution_id,
               {"state": contrib.state, "kind": body.kind, "ref": body.ref[:200],
                "verified_by": body.verified_by})
        return {"contribution_id": contribution_id, "state": contrib.state}

    # -- discussions -------------------------------------------------------------------
    @app.get("/api/v1/discussions", tags=["discussions"])
    def list_discussions(task_id: Optional[str] = None, page: int = Query(1, ge=1),
                         page_size: int = Query(20, ge=1, le=MAX_PAGE_SIZE),
                         _user: Optional[User] = Depends(optional_user)):
        if _user is None and not app.state.allow_anonymous_read:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                "Анонимное чтение отключено оператором")
        with session_scope(app.state.session_factory) as session:
            query = session.query(Discussion).filter_by(hidden=False)
            if task_id:
                query = query.filter_by(task_id=task_id)
            total = query.count()
            rows = (query.order_by(Discussion.created_at.desc())
                    .offset((page - 1) * page_size).limit(page_size).all())
        return {"total": total, "posts": [
            {"post_id": p.post_id, "task_id": p.task_id,
             "contribution_id": p.contribution_id, "parent_id": p.parent_id,
             "author_id": p.author_id, "body": p.body,
             "created_at": str(p.created_at)} for p in rows]}

    @app.post("/api/v1/discussions", status_code=201, tags=["discussions"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def post_discussion(body: dict, request: Request,
                        user: User = Depends(current_user),
                        idem: str = Header(alias="Idempotency-Key")):
        post_body = body.get("post", {})
        key = idempotency_key(request, user)

        def _do():
            with session_scope(app.state.session_factory) as session:
                parent_id = post_body.get("parent_id")
                notify_parent_author = None
                if parent_id:
                    parent = session.get(Discussion, parent_id)
                    if parent is not None and parent.author_id != user.id:
                        notify_parent_author = parent.author_id
                post = Discussion(post_id=os.urandom(16).hex(),
                                  task_id=post_body.get("task_id"),
                                  contribution_id=post_body.get("contribution_id"),
                                  parent_id=parent_id,
                                  author_id=user.id,
                                  body=post_body.get("body", "")[:8000])
                session.add(post)
                reply_to = notify_parent_author
                post_id = post.post_id
            audit(app, f"hub_user:{user.username}", "discussion.post",
                  f"discussion:{post_id}")
            notify(app, reply_to, "discussion_reply", "discussion", post_id,
                   {"task_id": post_body.get("task_id", ""),
                    "excerpt": post_body.get("body", "")[:200]})
            return 201, {"post_id": post_id}

        status_code, payload = run_idempotent(app, key, "post_discussion", _do,
                                            body_fingerprint(post_body))
        return Response(content=json.dumps(payload, ensure_ascii=False),
                        status_code=status_code, media_type="application/json")

    # -- reports/модерация ----------------------------------------------------------------
    @app.post("/api/v1/reports", status_code=201, tags=["moderation"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def submit_report(body: dict, request: Request,
                      user: User = Depends(current_user),
                      idem: str = Header(alias="Idempotency-Key")):
        report_body = body.get("report", {})
        key = idempotency_key(request, user)

        def _do():
            with session_scope(app.state.session_factory) as session:
                target_type = report_body.get("target_type", "")
                target_id = report_body.get("target_id", "")
                snapshot: dict = {}
                if target_type == "discussion":
                    target = session.get(Discussion, target_id)
                    if target is not None:
                        snapshot = {"body": target.body[:2000], "hidden": target.hidden}
                elif target_type == "contribution":
                    target = session.get(HubContribution, target_id)
                    if target is not None:
                        snapshot = {"state": target.state, "version": target.version,
                                   "author_alias": target.author_alias}
                elif target_type == "skill":
                    target = session.get(HubSkill, target_id)
                    if target is not None:
                        snapshot = {"name": target.name, "version": target.version,
                                   "state": target.state}
                report = Report(report_id=os.urandom(16).hex(),
                                reporter_id=user.id,
                                target_type=target_type,
                                target_id=target_id,
                                reason=report_body.get("reason", "")[:4000],
                                target_snapshot=snapshot)
                session.add(report)
            audit(app, f"hub_user:{user.username}", "report.submit",
                  f"report:{report.report_id}")
            return 201, {"report_id": report.report_id, "status": "open"}

        status_code, payload = run_idempotent(app, key, "submit_report", _do,
                                            body_fingerprint(report_body))
        return Response(content=json.dumps(payload, ensure_ascii=False),
                        status_code=status_code, media_type="application/json")

    @app.post("/api/v1/reports/{report_id}/resolve", tags=["moderation"])
    def resolve_report(report_id: str, body: dict,
                       user: User = Depends(current_user)):
        require_roles(user, ("moderator", "admin"))
        with session_scope(app.state.session_factory) as session:
            report = session.get(Report, report_id)
            if report is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Жалоба не найдена")
            report.status = "resolved"
            report.resolution = str(body.get("resolution", ""))[:4000]
            report.resolved_by = user.id
            if body.get("action") == "hide_discussion":
                session.query(Discussion).filter_by(
                    post_id=report.target_id).update({"hidden": True})
            session.add(report)
        audit(app, f"hub_user:{user.username}", "report.resolve",
              f"report:{report_id}")
        notify(app, report.reporter_id, "report_resolved", "report", report_id,
               {"resolution": str(body.get("resolution", ""))[:500],
                "action": body.get("action", "")})
        if report.target_type == "discussion":
            with session_scope(app.state.session_factory) as session:
                target = session.get(Discussion, report.target_id)
                if target is not None and target.author_id != report.reporter_id:
                    notify(app, target.author_id, "moderation_action",
                           "discussion", report.target_id,
                           {"action": body.get("action", "resolved"),
                            "resolution": str(body.get("resolution", ""))[:500]})
        return {"status": "resolved"}

    # -- skills ------------------------------------------------------------------------------
    @app.get("/api/v1/skills", tags=["skills"])
    def list_skills(q: str = Query("", max_length=200), tag: str = Query("",
                         max_length=64),
                    state: str = Query("active", pattern=
                                       "^(active|revoked|quarantined|"
                                       "superseded|all)$"),
                    latest_only: bool = True,
                    page: int = Query(1, ge=1),
                    page_size: int = Query(20, ge=1, le=MAX_PAGE_SIZE),
                    _user: Optional[User] = Depends(optional_user)):
        """Каталог навыков: поиск (q — name/applicability), фильтр по тегу и
        состоянию, только последние версии по умолчанию."""
        if _user is None and not app.state.allow_anonymous_read:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                "Анонимное чтение отключено оператором")
        with session_scope(app.state.session_factory) as session:
            query = session.query(HubSkill)
            if state != "all":
                query = query.filter(HubSkill.state == state)
            if q:
                like = f"%{q}%"
                query = query.filter(HubSkill.name.ilike(like)
                                     | HubSkill.applicability.ilike(like))
            all_rows = query.order_by(HubSkill.name, HubSkill.version.desc()).all()
            if tag:
                # тег — элемент JSON-списка: фильтрация в Python (DB-агностично;
                # contains() на JSON поддерживается только PostgreSQL)
                all_rows = [s for s in all_rows if tag in (s.tags or [])]
            if latest_only and state != "all":
                # по каждому имени — только максимальная версия
                # (сортировка по version.desc гарантирует: первая строка имени
                # и есть последняя версия); затем — пагинация
                seen: set[str] = set()
                latest = []
                for row in all_rows:
                    if row.name in seen:
                        continue
                    seen.add(row.name)
                    latest.append(row)
                all_rows = latest
            total = len(all_rows)
            start = (page - 1) * page_size
            rows = all_rows[start:start + page_size]
            return {"total": total, "page": page, "page_size": page_size,
                    "skills": [_skill_out(s) for s in rows]}

    @app.get("/api/v1/skills/{skill_id}", tags=["skills"])
    def get_skill(skill_id: str, _user: Optional[User] = Depends(optional_user)):
        if _user is None and not app.state.allow_anonymous_read:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                "Анонимное чтение отключено оператором")
        with session_scope(app.state.session_factory) as session:
            skill = session.get(HubSkill, skill_id)
        if skill is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Навык не найден")
        return _skill_out(skill)

    @app.post("/api/v1/skills", status_code=201, tags=["skills"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def publish_skill(body: dict, request: Request,
                      user: User = Depends(current_user),
                      idem: str = Header(alias="Idempotency-Key")):
        """Опубликовать навык (или новую версию) в каталог обмена навыками.

        Источник — принятый вклад (merged/released) с действующим согласием
        skill_export; публикатор — автор вклада. Новая версия публикуется
        через ``supersedes`` (skill_id предыдущей версии) либо через
        ``/skills/{skill_id}/versions``.
        """
        key = idempotency_key(request, user)
        data = body.get("skill", {})

        def _do():
            with session_scope(app.state.session_factory) as session:
                contrib = session.get(HubContribution,
                                       data.get("source_contribution_id", ""))
                if contrib is None:
                    return 404, {"error": "not_found", "message": "Вклад не найден"}
                if contrib.author_id != user.id:
                    return 403, {"error": "forbidden",
                                 "message": "Публиковать навык может только автор вклада"}
                if contrib.state not in ("merged", "released"):
                    return 409, {"error": "invalid_state",
                                 "message": "Навык публикуется только из принятого "
                                            "вклада (merged/released)"}
                if data.get("consent_ref") != contrib.consent_ref:
                    return 409, {"error": "consent_mismatch",
                                 "message": "consent_ref не совпадает с вкладом"}
                name = str(data.get("name", ""))[:200]
                if len(name) < 1:
                    return 400, {"error": "invalid_schema",
                                 "message": "name обязателен"}
                dependencies = _validate_dependencies(session, data.get("dependencies", []))
                if dependencies is None:
                    return 409, {"error": "dependency_unmet",
                                 "message": "Зависимость не найдена/неактивна/версия "
                                            "вне диапазона"}
                compatibility = _validate_compatibility(data.get("compatibility", {}))
                if compatibility is None:
                    return 400, {"error": "invalid_schema",
                                 "message": "compatibility: {dkp_ce_min?, dkp_ce_max?} "
                                            "(semver-строки)"}
                supersedes = data.get("supersedes") or None
                version = 1
                prev = None
                if supersedes:
                    prev = session.get(HubSkill, supersedes)
                    if prev is None:
                        return 404, {"error": "not_found",
                                     "message": "Предыдущая версия навыка не найдена"}
                    if prev.name != name:
                        return 409, {"error": "name_mismatch",
                                     "message": "supersedes должен ссылаться на "
                                                "версию того же имени"}
                    successor = (session.query(HubSkill)
                                 .filter_by(supersedes=supersedes).first())
                    if successor is not None:
                        return 409, {"error": "already_superseded",
                                     "message": f"Уже есть версия {successor.version}"}
                    version = prev.version + 1
                else:
                    dup = (session.query(HubSkill)
                           .filter_by(name=name, version=1, state="active").first())
                    if dup is not None:
                        return 409, {"error": "duplicate",
                                     "message": f"Навык {name!r} уже опубликован"}
                skill = HubSkill(
                    skill_id=os.urandom(16).hex(),
                    source_contribution_id=data["source_contribution_id"],
                    name=name, version=version,
                    applicability=str(data.get("applicability", ""))[:4000],
                    tests_ref=str(data.get("tests_ref", ""))[:500],
                    license=str(data.get("license", "AGPL-3.0-or-later")),
                    consent_ref=contrib.consent_ref or "",
                    signature_status=str(data.get("signature_status", "unsigned")),
                    state="active",
                    payload=data.get("payload", {}),
                    metadata_json=_sanitize_metadata(data.get("metadata", {})),
                    tags=_sanitize_tags(data.get("tags", [])),
                    compatibility=compatibility,
                    dependencies=dependencies,
                    supersedes=supersedes, author_id=user.id)
                session.add(skill)
                if prev is not None and prev.state == "active":
                    prev.state = "superseded"
                    session.add(prev)
                skill_id = skill.skill_id
                skill_state = skill.state
                skill_name = name
                contrib_author = contrib.author_id
            audit(app, f"hub_user:{user.username}", "skill.publish",
                  f"skill:{skill_id}")
            sync_event(app, "skill", skill_id, "created",
                       {"name": skill_name, "version": version})
            notify(app, contrib_author, "skill_published", "skill", skill_id,
                   {"name": skill_name, "version": version})
            return 201, {"skill": {"skill_id": skill_id, "name": skill_name,
                                  "version": version, "state": skill_state,
                                  "supersedes": supersedes}}

        status_code, payload = run_idempotent(app, key, "publish_skill", _do,
                                            body_fingerprint(data))
        return Response(content=json.dumps(payload, ensure_ascii=False,
                                                      default=str),
                        status_code=status_code, media_type="application/json")

    @app.post("/api/v1/skills/{skill_id}/versions", status_code=201,
              tags=["skills"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def publish_skill_version(skill_id: str, body: dict, request: Request,
                              user: User = Depends(current_user),
                              idem: str = Header(alias="Idempotency-Key")):
        """Опубликовать следующую версию существующего навыка (обновление)."""
        with session_scope(app.state.session_factory) as session:
            prev = session.get(HubSkill, skill_id)
            if prev is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND,
                                    "Навык не найден")
            prev_name = prev.name
            prev_source = prev.source_contribution_id
        merged = dict(body.get("skill", {}))
        merged["supersedes"] = skill_id
        merged.setdefault("name", prev_name)
        merged.setdefault("source_contribution_id", prev_source)
        # делегирование в publish_skill (прямая передача уже разрешённых
        # зависимостей; идемпотентность и валидация — общие)
        return publish_skill({"skill": merged}, request, user, idem)

    @app.get("/api/v1/skills/{skill_id}/versions", tags=["skills"])
    def skill_versions(skill_id: str,
                       _user: Optional[User] = Depends(optional_user)):
        """История версий навыка (lineage): цепочка supersedes туда и обратно,
        включая происхождение (source contribution)."""
        if _user is None and not app.state.allow_anonymous_read:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                "Анонимное чтение отключено оператором")
        with session_scope(app.state.session_factory) as session:
            skill = session.get(HubSkill, skill_id)
            if skill is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND,
                                    "Навык не найден")
            chain = [skill]
            # назад по цепочке
            current = skill
            while current.supersedes:
                prev = session.get(HubSkill, current.supersedes)
                if prev is None:
                    break
                chain.insert(0, prev)
                current = prev
            # вперёд по цепочке
            current = skill
            while True:
                nxt = (session.query(HubSkill)
                       .filter_by(supersedes=current.skill_id).first())
                if nxt is None:
                    break
                chain.append(nxt)
                current = nxt
        return {"versions": [_skill_out(s) for s in chain],
                "origin": {"source_contribution_id": skill.source_contribution_id,
                           "supersedes": skill.supersedes}}

    @app.get("/api/v1/skills/{skill_id}/package", tags=["skills"])
    def skill_package(skill_id: str,
                      _user: Optional[User] = Depends(optional_user)):
        """Скачать пакет навыка (skill.json + payload.json + README.md) для
        импорта в другой экземпляр DKP-ACE. Формат — как у локального
        экспорта (contracts/v1/skill_package.schema.json)."""
        if _user is None and not app.state.allow_anonymous_read:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                "Анонимное чтение отключено оператором")
        import io
        import zipfile
        with session_scope(app.state.session_factory) as session:
            skill = session.get(HubSkill, skill_id)
            if skill is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND,
                                    "Навык не найден")
            manifest = {
                "name": skill.name, "version": skill.version,
                "applicability": skill.applicability,
                "source_contribution_id": skill.source_contribution_id,
                "consent_ref": skill.consent_ref,
                "tests_ref": skill.tests_ref,
                "license": skill.license,
                "tags": skill.tags or [],
                "compatibility": skill.compatibility or {},
                "dependencies": skill.dependencies or [],
                "metadata": skill.metadata_json or {},
                "origin_hub_skill_id": skill.skill_id,
            }
            payload = dict(skill.payload or {})
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("skill.json", json.dumps(manifest, ensure_ascii=False,
                                                 indent=2))
            zf.writestr("payload.json", json.dumps(payload, ensure_ascii=False,
                                                   indent=2))
            zf.writestr("README.md",
                        f"# Skill: {manifest['name']} v{manifest['version']}\n\n"
                        f"Origin contribution: {manifest['source_contribution_id']}\n"
                        "Package exported from DKP-CE Community Hub.\n")
        buf.seek(0)
        return Response(content=buf.read(), media_type="application/zip",
                        headers={"Content-Disposition":
                                 f'attachment; filename="skill_{skill_id[:12]}.zip"'})

    @app.post("/api/v1/skills/{skill_id}/revoke", tags=["skills"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def revoke_skill(skill_id: str, body: dict,
                     user: User = Depends(current_user)):
        require_roles(user, ("moderator", "admin"))
        reason = str(body.get("reason", ""))[:2000]
        if len(reason) < 5:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "Причина отзыва обязательна")
        with session_scope(app.state.session_factory) as session:
            skill = session.get(HubSkill, skill_id)
            if skill is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Навык не найден")
            skill.state = "revoked"
            session.add(skill)
            skill_author = skill.author_id
            # зависимые навыки того же источника — карантин
            dependents = (session.query(HubSkill)
                          .filter(HubSkill.source_contribution_id ==
                                  skill.source_contribution_id)
                          .filter(HubSkill.skill_id != skill.skill_id)
                          .filter(HubSkill.state == "active").all())
            for dep in dependents:
                dep.state = "quarantined"
                session.add(dep)
            dependent_ids = [d.skill_id for d in dependents]
        audit(app, f"hub_user:{user.username}", "skill.revoke", f"skill:{skill_id}")
        sync_event(app, "skill", skill_id, "state_changed", {"state": "revoked"})
        notify(app, skill_author, "skill_state_changed", "skill", skill_id,
               {"state": "revoked", "reason": reason[:500],
                "dependents_quarantined": dependent_ids})
        return {"state": "revoked",
                "dependents_quarantined": dependent_ids}

    # -- экспорт/удаление данных пользователя ----------------------------------------------
    @app.get("/api/v1/users/me/export", tags=["privacy"])
    def export_my_data(user: User = Depends(current_user)):
        with session_scope(app.state.session_factory) as session:
            contribs = (session.query(HubContribution)
                         .filter_by(author_id=user.id).all())
            posts = session.query(Discussion).filter_by(author_id=user.id).all()
        return {
            "user_id": user.id, "username": user.username,
            "roles": user.roles,
            "contributions": [_contrib_out(c) for c in contribs],
            "discussion_posts": [{"post_id": p.post_id, "body": p.body,
                                  "created_at": str(p.created_at)} for p in posts],
            "note": "Публичные Git-копии принятых вкладов необратимы; "
                    "экспорт содержит только данные Hub",
        }

    @app.delete("/api/v1/users/me/data", tags=["privacy"])
    def delete_my_data(user: User = Depends(current_user)):
        with session_scope(app.state.session_factory) as session:
            (session.query(Discussion).filter_by(author_id=user.id)
             .update({"hidden": True}))
            (session.query(HubContribution).filter_by(author_id=user.id)
             .update({"author_alias": None}))
            user = session.get(User, user.id)
            user.deleted_at = utc_now()
            user.active = False
            session.add(user)
        audit(app, f"hub_user:{user.username}", "data.delete",
              f"user:{user.id}")
        return {"status": "deleted",
                "note": "Псевдонимы скрыты, обсуждения скрыты. "
                        "Принятые вклады остаются в истории Git — это необратимо."}

    # -- change feed -------------------------------------------------------------------------
    @app.get("/api/v1/sync/feed", tags=["sync"])
    def pull_feed(since: str = Query("", max_length=40), page: int = Query(1, ge=1),
                  page_size: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
                  user: User = Depends(current_user)):
        with session_scope(app.state.session_factory) as session:
            query = session.query(SyncEvent)
            if since:
                try:
                    since_seq = int(since)
                    query = query.filter(SyncEvent.seq > since_seq)
                except ValueError:
                    pass
            total = query.count()
            rows = (query.order_by(SyncEvent.seq.asc())
                    .offset((page - 1) * page_size).limit(page_size).all())
            last_seq = rows[-1].seq if rows else 0
        return {"total": total, "events": [
            {"seq": e.seq, "kind": e.kind, "entity_id": e.entity_id,
             "action": e.action, "payload": e.payload,
             "created_at": str(e.created_at)} for e in rows],
            "until": str(last_seq)}

    # -- уведомления о состоянии вклада (DEV-002 §1) -----------------------------
    @app.get("/api/v1/notifications", tags=["notifications"])
    def list_notifications(unread_only: bool = False,
                           page: int = Query(1, ge=1),
                           page_size: int = Query(20, ge=1, le=MAX_PAGE_SIZE),
                           user: User = Depends(current_user)):
        """Личные уведомления пользователя (состояние вкладов, ревью,
        модерация, навыки, ответы в обсуждениях)."""
        with session_scope(app.state.session_factory) as session:
            query = session.query(HubNotification).filter_by(user_id=user.id)
            if unread_only:
                query = query.filter(HubNotification.read_at.is_(None))
            total = query.count()
            unread = (session.query(HubNotification)
                      .filter_by(user_id=user.id)
                      .filter(HubNotification.read_at.is_(None)).count())
            rows = (query.order_by(HubNotification.created_at.desc())
                    .offset((page - 1) * page_size).limit(page_size).all())
            return {"total": total, "unread": unread, "page": page,
                    "page_size": page_size,
                    "notifications": [_notification_out(n) for n in rows]}

    @app.post("/api/v1/notifications/read", tags=["notifications"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def mark_notifications_read(body: dict,
                                user: User = Depends(current_user)):
        """Отметить уведомления прочитанными (по списку id или все)."""
        ids = body.get("notification_ids") or []
        with session_scope(app.state.session_factory) as session:
            query = (session.query(HubNotification)
                     .filter_by(user_id=user.id)
                     .filter(HubNotification.read_at.is_(None)))
            if ids:
                query = query.filter(
                    HubNotification.notification_id.in_(ids[:100]))
            query.update({HubNotification.read_at: utc_now()},
                         synchronize_session=False)
            session.commit()
            return {"status": "ok"}

    # -- история изменений (DEV-002 §1: просмотр истории) -------------------------
    @app.get("/api/v1/tasks/{task_id}/history", tags=["tasks"])
    def task_history(task_id: str, page: int = Query(1, ge=1),
                     page_size: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
                     _user: Optional[User] = Depends(optional_user)):
        """История изменений задачи: события ленты + версии вкладов по ней."""
        if _user is None and not app.state.allow_anonymous_read:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                "Анонимное чтение отключено оператором")
        with session_scope(app.state.session_factory) as session:
            task = session.get(HubTask, task_id)
            if task is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Задача не найдена")
            events = (session.query(SyncEvent)
                      .filter(SyncEvent.kind == "task",
                              SyncEvent.entity_id == task_id)
                      .order_by(SyncEvent.seq.desc())
                      .offset((page - 1) * page_size).limit(page_size).all())
            contributions = (session.query(HubContribution)
                             .filter_by(task_id=task_id)
                             .order_by(HubContribution.created_at.desc()).all())
            return {"task_id": task_id, "title": task.title,
                    "task_version": task.version,
                    "events": [{"seq": e.seq, "action": e.action,
                                "payload": e.payload,
                                "created_at": str(e.created_at)} for e in events],
                    "contributions": [
                        {"contribution_id": c.contribution_id,
                         "state": c.state, "version": c.version,
                         "author_alias": c.author_alias,
                         "updated_at": str(c.updated_at)}
                        for c in contributions]}

    @app.get("/api/v1/contributions/{contribution_id}/history",
             tags=["contributions"])
    def contribution_history(contribution_id: str, page: int = Query(1, ge=1),
                             page_size: int = Query(50, ge=1, le=MAX_PAGE_SIZE),
                             _user: Optional[User] = Depends(optional_user)):
        """История изменений вклада: события, версии, ревью и внешние
        доказательства (merge/release)."""
        if _user is None and not app.state.allow_anonymous_read:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                                "Анонимное чтение отключено оператором")
        with session_scope(app.state.session_factory) as session:
            contrib = session.get(HubContribution, contribution_id)
            if contrib is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Вклад не найден")
            events = (session.query(SyncEvent)
                      .filter(SyncEvent.kind == "contribution",
                              SyncEvent.entity_id == contribution_id)
                      .order_by(SyncEvent.seq.desc())
                      .offset((page - 1) * page_size).limit(page_size).all())
            reviews = (session.query(HubReview)
                       .filter_by(contribution_id=contribution_id)
                       .order_by(HubReview.created_at.desc()).all())
            evidence = (contrib.artifact or {}).get("external_evidence")
            return {"contribution_id": contribution_id,
                    "state": contrib.state, "version": contrib.version,
                    "events": [{"seq": e.seq, "action": e.action,
                                "payload": e.payload,
                                "created_at": str(e.created_at)} for e in events],
                    "reviews": [{"review_id": r.review_id,
                                 "decision": r.decision,
                                 "reasons": r.reasons,
                                 "artifact_digest": r.artifact_digest,
                                 "created_at": str(r.created_at)}
                                for r in reviews],
                    "external_evidence": evidence}

    # -- очередь модерации (DEV-002 §1: жалобы и модерация) -----------------------
    @app.get("/api/v1/reports", tags=["moderation"])
    def list_reports(status_filter: str = Query("open", pattern=
                      "^(open|resolved|all)$"),
                     page: int = Query(1, ge=1),
                     page_size: int = Query(20, ge=1, le=MAX_PAGE_SIZE),
                     user: User = Depends(current_user)):
        """Очередь жалоб для модераторов (снимок целевого объекта включён)."""
        require_roles(user, ("moderator", "admin"))
        with session_scope(app.state.session_factory) as session:
            query = session.query(Report)
            if status_filter != "all":
                query = query.filter(Report.status == status_filter)
            total = query.count()
            rows = (query.order_by(Report.created_at.desc())
                    .offset((page - 1) * page_size).limit(page_size).all())
            return {"total": total, "page": page, "page_size": page_size,
                    "reports": [_report_out(r) for r in rows]}

    @app.get("/api/v1/reports/{report_id}", tags=["moderation"])
    def get_report(report_id: str, user: User = Depends(current_user)):
        require_roles(user, ("moderator", "admin"))
        with session_scope(app.state.session_factory) as session:
            report = session.get(Report, report_id)
        if report is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Жалоба не найдена")
        return _report_out(report)

    # -- резервное копирование и восстановление (DEV-002 §2) ---------------------
    @app.post("/api/v1/admin/backup", tags=["maintenance"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def create_backup(body: dict, user: User = Depends(current_user)):
        """Создать снапшот всех данных Hub (JSON, контрольная сумма). Admin."""
        require_roles(user, ("admin",))
        directory = os.environ.get(
            "DKP_CE_HUB_BACKUP_DIR",
            os.path.join(os.path.dirname(_default_db_path()), "backups"))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        path = os.path.join(directory, f"hub-backup-{stamp}.json")
        info = backup_to_file(app.state.engine, path)
        audit(app, f"hub_user:{user.username}", "admin.backup",
              f"backup:{info['content_sha256'][:16]}")
        return info

    @app.post("/api/v1/admin/restore", tags=["maintenance"],
              dependencies=[Depends(rate_limit(mutation=True))])
    def restore_backup(body: dict, user: User = Depends(current_user)):
        """Восстановить данные из снапшота. Деструктивно: перезаписывает
        текущие данные; требует confirm=true и явного включения оператором
        (DKP_CE_HUB_ALLOW_RESTORE=1)."""
        require_roles(user, ("admin",))
        if os.environ.get("DKP_CE_HUB_ALLOW_RESTORE", "0") != "1":
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                "Восстановление отключено оператором "
                "(DKP_CE_HUB_ALLOW_RESTORE=1 для включения)")
        if body.get("confirm") is not True:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "Требуется confirm=true (данные будут "
                                "перезаписаны)")
        path = str(body.get("path", ""))
        if not path or ".." in path or path.startswith("/"):
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "path — относительный путь внутри каталога "
                                "снапшотов")
        directory = os.environ.get(
            "DKP_CE_HUB_BACKUP_DIR",
            os.path.join(os.path.dirname(_default_db_path()), "backups"))
        full = os.path.abspath(os.path.join(directory, path))
        if not full.startswith(os.path.abspath(directory)):
            raise HTTPException(status.HTTP_400_BAD_REQUEST,
                                "Путь вне каталога снапшотов запрещён")
        try:
            info = restore_from_file(app.state.engine, full, confirm=True)
        except Exception as exc:  # noqa: BLE001 — BackupError и ошибки схемы
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
        audit(app, f"hub_user:{user.username}", "admin.restore",
              f"backup:{path}")
        return info

    @app.get("/api/v1/admin/backups", tags=["maintenance"])
    def list_backups(user: User = Depends(current_user)):
        """Список доступных снапшотов (path, размер, контрольная сумма)."""
        require_roles(user, ("admin",))
        directory = os.environ.get(
            "DKP_CE_HUB_BACKUP_DIR",
            os.path.join(os.path.dirname(_default_db_path()), "backups"))
        result = []
        if os.path.isdir(directory):
            for name in sorted(os.listdir(directory)):
                if not name.endswith(".json"):
                    continue
                full = os.path.join(directory, name)
                try:
                    verified = verify_backup_file(full)
                    result.append({"name": name,
                                   "size_bytes": os.path.getsize(full),
                                   **verified})
                except Exception:  # noqa: BLE001 — повреждённые пропускаем
                    result.append({"name": name, "digest_ok": False,
                                   "size_bytes": os.path.getsize(full)})
        return {"backups": result}

    return app


# ---------------------------------------------------------------------------
# Проекции (публичные DTO)
# ---------------------------------------------------------------------------

_SEMVER_RE = r"^\d+\.\d+\.\d+$"


def _validate_dependencies(session, dependencies) -> list[dict] | None:
    """Проверить зависимости навыка: каждая ссылается на существующий
    АКТИВНЫЙ навык с версией в заданном диапазоне. None — не выполнено."""
    if not isinstance(dependencies, list):
        return None
    cleaned = []
    for dep in dependencies[:20]:
        if not isinstance(dep, dict) or not dep.get("skill_id"):
            return None
        target = session.get(HubSkill, dep["skill_id"])
        if target is None or target.state != "active":
            return None
        v_min = int(dep.get("version_min", 1))
        v_max = int(dep.get("version_max", 10 ** 9))
        if not (v_min <= target.version <= v_max):
            return None
        cleaned.append({"skill_id": dep["skill_id"], "version_min": v_min,
                        "version_max": v_max})
    return cleaned


def _validate_compatibility(compatibility) -> dict | None:
    """Совместимость версий: {dkp_ce_min?, dkp_ce_max?} — semver-строки."""
    if not isinstance(compatibility, dict):
        return None
    import re
    cleaned = {}
    for key in ("dkp_ce_min", "dkp_ce_max"):
        if key in compatibility and compatibility[key]:
            value = str(compatibility[key])
            if not re.match(_SEMVER_RE, value):
                return None
            cleaned[key] = value
    return cleaned


def _sanitize_metadata(metadata) -> dict:
    """Метаданные навыка: плоский JSON с ограничением размера."""
    if not isinstance(metadata, dict):
        return {}
    out = {}
    for key, value in list(metadata.items())[:32]:
        k = str(key)[:64]
        out[k] = str(value)[:2000] if not isinstance(value, (int, float, bool,
                                                             type(None))) \
            else value
    return out


def _sanitize_tags(tags) -> list[str]:
    if not isinstance(tags, list):
        return []
    return [str(t).strip()[:64] for t in tags[:16] if str(t).strip()]

def _task_out(t: HubTask) -> dict:
    return {"task_id": t.task_id, "module": t.module, "base_commit": t.base_commit,
            "title": t.title, "objective": t.objective, "acceptance": t.acceptance,
            "risk_class": t.risk_class, "prerequisites": t.prerequisites,
            "license": t.license, "language": t.language,
            "claimed_skills": t.claimed_skills,
            "estimated_minutes": t.estimated_minutes,
            "contribution_type": t.contribution_type, "version": t.version,
            "created_at": str(t.created_at)}


def _contrib_out(c: HubContribution) -> dict:
    """Публичная проекция: без приватного author_id (только alias)."""
    return {"contribution_id": c.contribution_id, "task_id": c.task_id,
            "author_alias": c.author_alias, "roles": c.roles,
            "consent_ref": c.consent_ref, "artifact_hash": c.artifact_hash,
            "artifact": c.artifact, "test_evidence": c.test_evidence,
            "model_provenance": c.model_provenance, "state": c.state,
            "version": c.version, "created_at": str(c.created_at)}


def _skill_out(s: HubSkill) -> dict:
    return {"skill_id": s.skill_id,
            "source_contribution_id": s.source_contribution_id,
            "name": s.name, "version": s.version,
            "applicability": s.applicability, "tests_ref": s.tests_ref,
            "license": s.license, "consent_ref": s.consent_ref,
            "signature_status": s.signature_status, "state": s.state,
            "metadata": s.metadata_json or {}, "tags": s.tags or [],
            "compatibility": s.compatibility or {},
            "dependencies": s.dependencies or [],
            "supersedes": s.supersedes, "author_id": s.author_id,
            "created_at": str(s.created_at)}


def _notification_out(n: HubNotification) -> dict:
    return {"notification_id": n.notification_id, "kind": n.kind,
            "entity_type": n.entity_type, "entity_id": n.entity_id,
            "payload": n.payload or {},
            "read": n.read_at is not None,
            "created_at": str(n.created_at)}


def _report_out(r: Report) -> dict:
    return {"report_id": r.report_id, "target_type": r.target_type,
            "target_id": r.target_id, "reason": r.reason, "status": r.status,
            "resolution": r.resolution,
            "target_snapshot": r.target_snapshot or {},
            "created_at": str(r.created_at)}


def _default_db_path() -> str:
    """Путь к файловой БД демо-режима (для каталога снапшотов)."""
    from .db import default_hub_path
    return default_hub_path()
