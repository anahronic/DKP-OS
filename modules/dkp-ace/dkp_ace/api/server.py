# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP-адаптер DKP-CE ⇄ DKP-ACE (ACE-R15; протокол ACE v1).

Контракт: references/ce/ace.py (HTTPACEProvider) и
references/ce/ace_protocol.schema.json:
* GET  /capabilities
* POST /jobs                      (submit)
* GET  /jobs/{id}                 (status)
* GET  /jobs/{id}/result
* POST /jobs/{id}/cancel

Безопасность (ACE-R15):
* выключен по умолчанию (запуск — явное действие CLI/GUI);
* bind ТОЛЬКО 127.0.0.1 (loopback);
* аутентификация Bearer: токен генерируется при старте, НЕ пишется в
  SQLite (только в память и однажды в stderr для владельца);
* rate limit (скользящее окно), лимит размера тела и времени задания;
* CORS выключен (никакого wildcard);
* результат — только ПРЕДЛОЖЕННЫЕ артефакты + provenance; применение —
  отдельное решение человека (никаких прав из payload);
* задания принадлежат субъекту токена; произвольные пути недоступны.
"""
from __future__ import annotations

import json
import secrets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from dkp_ace.domain import JobRecord, JobStatus, JobType
from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.ports import GenerateRequest
from dkp_ace.ports.host_services import CancelToken

MAX_BODY_BYTES = 2 * 1024 * 1024
RATE_LIMIT = (60, 60)          # 60 запросов / 60 секунд
MAX_CONCURRENT_JOBS = 2
DEFAULT_MAX_TOKENS = 200

# шаблоны промптов по типам заданий (входные права — ЗАПРОС, не грант)
JOB_PROMPTS = {
    JobType.DRAFT_SPEC: "Черновик спецификации задачи по описанию: {input}",
    JobType.EXPLAIN: "Объяснение фрагмента простыми словами: {input}",
    JobType.SPLIT_TASK: "Разбить задачу на подзадачи: {input}",
    JobType.PROPOSE_PATCH: "Предложить патч для кода: {input}",
    JobType.PROPOSE_TESTS: "Предложить тесты для: {input}",
    JobType.TRANSLATE: "Перевод текста: {input}",
    JobType.CANDIDATE_SKILL: "Описание навыка по проверенному опыту: {input}",
}


class _RateLimiter:
    def __init__(self, limit: int, window: int):
        self._limit, self._window = limit, window
        self._hits: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            bucket = self._hits.setdefault(key, [])
            bucket[:] = [t for t in bucket if now - t < self._window]
            if len(bucket) >= self._limit:
                raise HTTPException(429, "Превышен лимит запросов")
            bucket.append(now)


def create_app(services, token: Optional[str] = None,
               bind_note: bool = True) -> FastAPI:
    """Фабрика приложения адаптера. services — Services (application)."""
    app = FastAPI(title="DKP-ACE adapter", version="0.1.0",
                  docs_url=None, redoc_url=None, openapi_url=None)
    state_token = token or secrets.token_urlsafe(24)
    if bind_note and token is None:
        # токен НИКОГДА не пишется в БД; однажды печатается владельцу
        print(f"[dkp-ace] локальный токен адаптера: {state_token}",
              file=sys.stderr)
    app.state.services = services
    app.state.token = state_token
    app.state.rate = _RateLimiter(*RATE_LIMIT)
    app.state.jobs: dict[str, JobRecord] = {}
    app.state.tokens: dict[str, CancelToken] = {}
    app.state.pool = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_JOBS,
                                        thread_name_prefix="ace-job")
    app.state.subject_jobs: dict[str, list[str]] = {}

    def _auth(authorization: str) -> str:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "Требуется Bearer-токен")
        if not secrets.compare_digest(authorization[7:], app.state.token):
            raise HTTPException(401, "Неверный токен")
        return "api-subject"

    def _check_size(request: Request) -> None:
        length = request.headers.get("content-length")
        if length and int(length) > MAX_BODY_BYTES:
            raise HTTPException(413, "Тело запроса превышает лимит")

    # -- endpoints ------------------------------------------------------------

    @app.get("/capabilities")
    def capabilities(authorization: str = Header(default="")):
        _auth(authorization)
        app.state.rate.check("api")
        engine_caps = [
            {"provider": c.provider, "available": c.available,
             "model": c.model, "engine_kind": c.engine_kind,
             "streaming": c.streaming, "context_limit": c.context_limit,
             "note": c.note}
            for c in services.models.capabilities()]
        job_types = [t.value for t in JobType
                     if any(c["available"] for c in engine_caps)]
        return {"provider": "dkp-ace", "available": bool(job_types),
                "job_types": job_types,
                "engines": engine_caps,
                "message": "Локальный адаптер DKP-ACE (loopback); артефакты "
                           "только предложенные"}

    @app.post("/jobs")
    async def submit_job(request: Request,
                         authorization: str = Header(default="")):
        _auth(authorization)
        app.state.rate.check("api")
        _check_size(request)
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            raise HTTPException(413, "Тело запроса превышает лимит")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HTTPException(400, "Некорректный JSON")
        job = _validate_job(body)
        app.state.jobs[job.job_id] = job
        app.state.subject_jobs.setdefault(job.subject, []).append(job.job_id)
        app.state.pool.submit(_run_job, app, job)
        return Response(
            content=json.dumps({"job_id": job.job_id}),
            media_type="application/json", status_code=202)

    @app.get("/jobs/{job_id}")
    def job_status(job_id: str, authorization: str = Header(default="")):
        _auth(authorization)
        app.state.rate.check("api")
        job = _owned_job(app, job_id)
        return {"job_id": job.job_id, "status": job.status.value,
                "message": job.message, "progress": job.progress}

    @app.get("/jobs/{job_id}/result")
    def job_result(job_id: str, authorization: str = Header(default="")):
        _auth(authorization)
        app.state.rate.check("api")
        job = _owned_job(app, job_id)
        return JSONResponse({
            "job_id": job.job_id, "status": job.status.value,
            "artifacts": job.artifacts,
            "provenance": job.provenance,
            "message": job.message,
        })

    @app.post("/jobs/{job_id}/cancel")
    def job_cancel(job_id: str, authorization: str = Header(default="")):
        _auth(authorization)
        app.state.rate.check("api")
        job = _owned_job(app, job_id)
        cancel_token = app.state.tokens.get(job.job_id)
        cancelled = False
        if cancel_token is not None and job.status in (JobStatus.PENDING,
                                                       JobStatus.RUNNING):
            cancel_token.cancel()
            cancelled = True
        return {"job_id": job.job_id, "cancelled": cancelled}

    @app.on_event("shutdown")
    def shutdown() -> None:
        for token in app.state.tokens.values():
            token.cancel()
        app.state.pool.shutdown(wait=False, cancel_futures=True)

    return app


def _validate_job(body: dict) -> JobRecord:
    """Валидация запроса задания (протокол ACE v1). Входные права —
    запрос, не грант: любые scope-поля фиксируются, но не расширяют
    полномочия (проверяет PolicyGate при исполнении)."""
    job_type = str(body.get("job_type", ""))
    if job_type not in JobType.all():
        raise HTTPException(400, f"Неизвестный job_type: {job_type}")
    payload = body.get("payload")
    if not isinstance(payload, dict) or not payload:
        raise HTTPException(400, "payload обязателен (объект)")
    scope = body.get("scope") if isinstance(body.get("scope"), dict) else {}
    expiry = int(scope.get("expiry_seconds", 600))
    if not (1 <= expiry <= 3600):
        raise HTTPException(400, "expiry_seconds: 1..3600")
    from dkp_ace.domain import to_iso, utc_now
    from datetime import timedelta
    return JobRecord(
        job_type=job_type, payload=payload, scope=scope,
        budget=body.get("budget") if isinstance(body.get("budget"), dict)
        else {},
        subject="api-subject", status=JobStatus.PENDING,
        expires_at=to_iso(utc_now() + timedelta(seconds=expiry)))


def _owned_job(app: FastAPI, job_id: str) -> JobRecord:
    job = app.state.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "Задание не найдено")
    # изоляция: только задания субъекта токена
    if job.subject != "api-subject":
        raise HTTPException(403, "Чужое задание")
    return job


def _run_job(app: FastAPI, job: JobRecord) -> None:
    """Исполнение задания: маршрутизация по типу через инференс-движок с
    проверкой прав (PolicyGate); результат — предложенный артефакт."""
    services = app.state.services
    cancel_token = CancelToken()
    app.state.tokens[job.job_id] = cancel_token
    job.status = JobStatus.RUNNING
    try:
        # лимит времени: watchdog-поток отменяет задание по expiry
        deadline = time.monotonic() + int(
            job.scope.get("expiry_seconds", 600))

        def watchdog() -> None:
            while not cancel_token.cancelled:
                if time.monotonic() > deadline:
                    cancel_token.cancel()
                    return
                time.sleep(0.5)

        watchdog_thread = threading.Thread(target=watchdog, daemon=True)
        watchdog_thread.start()
        try:
            services.ctx.authorize("jobs.submit", f"job:{job.job_type}")
            # candidate_skill требует явного согласия в payload
            if job.job_type == JobType.CANDIDATE_SKILL and \
                    not job.payload.get("consent_ref"):
                job.status = JobStatus.REJECTED
                job.message = ("candidate_skill требует consent_ref "
                               "(согласие на экспорт навыка)")
                return
            template = JOB_PROMPTS[JobType(job.job_type)]
            user_input = _user_input(job.payload)
            prompt = template.format(input=user_input)[:4000]
            request = GenerateRequest(
                prompt=prompt, max_tokens=DEFAULT_MAX_TOKENS,
                temperature=0.4, seed=7, context_limit=2048)
            chunk = services.models.generate(request, token=cancel_token)
            if chunk.finish_reason == "cancelled":
                job.status = JobStatus.CANCELLED
                job.message = "Отменено (токен/срок)"
                return
            job.artifacts = [{
                "kind": f"ace.{job.job_type}",
                "content": chunk.text[:20000],
                "hash": _artifact_hash(chunk.text),
            }]
            job.provenance = {
                "provider": "dkp-ace",
                "model": services.models.active_engine,
                "deterministic": False,
                "note": "Предложенный артефакт локального движка; "
                        "применение — отдельное решение человека",
            }
            job.status = JobStatus.COMPLETED
        finally:
            watchdog_thread.join(timeout=1.0)
    except Error as exc:
        job.status = JobStatus.REJECTED if exc.code in (
            ErrorCode.POLICY_DENIED, ErrorCode.INVALID_SCHEMA,
            ErrorCode.CONSENT_REQUIRED) else JobStatus.FAILED
        job.message = f"[{exc.code.value}] {exc.message}"
    except Exception as exc:  # noqa: BLE001 — честный failed
        job.status = JobStatus.FAILED
        job.message = f"{type(exc).__name__}: {exc}"
    finally:
        app.state.tokens.pop(job.job_id, None)
        # результат хранится ограниченное время (срок задания)
        services.ctx.storage.job_save(job)


def _user_input(payload: dict) -> str:
    for key in ("text", "input", "description", "content", "prompt"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value[:4000]
    return json.dumps(payload, ensure_ascii=False)[:2000]


def _artifact_hash(content: str) -> str:
    from dkp_ace.domain import sha256_hex
    return sha256_hex(content.encode("utf-8"))
