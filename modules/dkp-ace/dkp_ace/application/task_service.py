# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Задачи DKP-ACE в общем планировщике DKP OS (S-25 §9 общий диспетчер вычислений; §10 сценарии A, B, E, F).

Пользователь (или другая подсистема через DKP OS) ставит задачу; ACE проверяет права и параметры сразу, а
вычисление идёт **задачей планировщика DKP OS** (порт ``tasks``: владелец ``plugin:dkp-ace``, признак ИИ,
бюджет по времени). Поэтому задачу видно в общем списке задач, её отменяет пользователь, её останавливает
«Остановить всю ИИ-активность», а при отключении ACE хост снимает все его задачи.

Состояние согласовано в любой момент:
* запись задания (``jobs`` ACE) создаётся до постановки в очередь и проходит pending → running →
  completed | cancelled | failed; отменённая до старта или прерванная задача не остаётся в pending/running:
  ``reconcile`` сверяет записи с планировщиком (и после перезапуска DKP OS помечает прерванные);
* право ``inference.generate`` перепроверяется перед стартом и после каждого куска генерации: отзыв
  останавливает генерацию, а не только следующую задачу;
* результат сохраняется (сценарий A) и выдаётся только владельцу задачи. Материалы другой подсистемы
  (S-25 §8.1): текст запроса не сохраняется (только хеш и длина), личная память ACE не подмешивается,
  результат удаляется после выдачи владельцу или по сроку.
"""
from __future__ import annotations

import hashlib
import threading
from datetime import timedelta

from dkp_ace.domain import JobRecord, JobStatus, to_iso, utc_now
from dkp_ace.domain.errors import Error, ErrorCode

JOB_TYPE = "compute.generate"
MAX_PROMPT = 20000
MAX_SYSTEM = 4000
FOREIGN_RETENTION = timedelta(hours=1)
FINAL = (JobStatus.COMPLETED, JobStatus.CANCELLED, JobStatus.FAILED,
         JobStatus.REJECTED)
USER_OWNER = "user"


class TaskService:
    def __init__(self, ctx, chat):
        self._ctx, self._chat = ctx, chat
        self._lock = threading.Lock()

    # -- порт планировщика ---------------------------------------------------------------

    def _scheduler(self):
        port = getattr(self._ctx.host, "tasks", None)
        if port is None:
            raise Error(ErrorCode.INVALID_STATE,
                        "Планировщик задач DKP OS не выдан DKP-ACE: задачи "
                        "выполняются только в DKP OS")
        return port

    def _allowed(self) -> bool:
        gate, actor = self._ctx.gate, self._ctx.actor()
        return all(gate.check(actor, op, res).allowed for op, res in
                   (("inference.generate", "inference:*"),
                    ("jobs.submit", "jobs:*")))

    # -- постановка ----------------------------------------------------------------------

    def submit(self, owner: str, params: dict) -> dict:
        """Принять задачу владельца ``owner`` («user» или «plugin:<id>»)."""
        self._ctx.authorize("jobs.submit", "jobs:*")
        self._ctx.authorize("inference.generate", "inference:*")
        prompt = params.get("prompt")
        system = params.get("system", "") or ""
        if not isinstance(prompt, str) or not prompt.strip() or \
                len(prompt) > MAX_PROMPT:
            raise Error(ErrorCode.INVALID_SCHEMA,
                        f"prompt: непустая строка до {MAX_PROMPT} символов")
        if not isinstance(system, str) or len(system) > MAX_SYSTEM:
            raise Error(ErrorCode.INVALID_SCHEMA,
                        f"system: строка до {MAX_SYSTEM} символов")
        own = owner == USER_OWNER
        if params.get("use_memory") and not own:
            raise Error(ErrorCode.MEMORY_SCOPE_DENIED,
                        "Память ACE подмешивается только в задачи "
                        "пользователя (S-25 §8.1)")
        wall = float(params.get("wall_seconds", 600))
        scheduler = self._scheduler()
        self._ctx.storage.jobs_sweep_expired()
        digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        payload = {"prompt_sha256": digest, "prompt_chars": len(prompt)}
        if own:
            payload.update(prompt=prompt, system=system)
        job = JobRecord(
            job_type=JOB_TYPE, payload=payload, subject=owner,
            scope={"network": False, "memory": bool(params.get("use_memory"))},
            budget={"wall_seconds": wall,
                    "max_tokens": int(params.get("max_tokens", 256))},
            status=JobStatus.PENDING,
            expires_at="" if own else to_iso(utc_now() + FOREIGN_RETENTION))
        self._ctx.storage.job_save(job)
        from dkpreadeditor.core.tasks import Budget, TaskSpec
        spec = TaskSpec("ace.compute", "plugin:dkp-ace",
                        "DKP-ACE: вычисление" + ("" if own else f" для {owner}"),
                        budget=Budget(wall_seconds=wall), ai=True)
        request = {"prompt": prompt, "system": system,
                   "max_tokens": int(params.get("max_tokens", 256)),
                   "temperature": float(params.get("temperature", 0.2)),
                   "seed": params.get("seed"),
                   "use_memory": bool(params.get("use_memory"))}
        task_id = scheduler.submit(
            spec, lambda tctx: self._run(job.job_id, request, tctx))
        with self._lock:
            current = self._ctx.storage.job_get(job.job_id)
            if current is not None:
                current.provenance = dict(current.provenance, task_id=task_id)
                self._ctx.storage.job_save(current)
        self._ctx.bus.publish("ace.job.submitted", {"job_id": job.job_id})
        return {"job_id": job.job_id, "task_id": task_id, "status": "pending"}

    def submit_params(self, params: dict, owner: str) -> dict:
        """Обработчик команды ``ace.task`` (параметры уже проверены схемой хоста)."""
        return self.submit(owner, params)

    # -- исполнение (поток планировщика) ------------------------------------------------

    def _finish(self, job_id: str, status: JobStatus, message: str = "",
                artifacts=None, provenance=None) -> None:
        with self._lock:
            job = self._ctx.storage.job_get(job_id)
            if job is None or job.status in FINAL:
                return
            job.status, job.message = status, message[:500]
            job.progress = 1.0 if status == JobStatus.COMPLETED else job.progress
            if artifacts is not None:
                job.artifacts = artifacts
            if provenance is not None:
                job.provenance = dict(job.provenance, **provenance)
            job.updated_at = to_iso(utc_now())
            self._ctx.storage.job_save(job)
        self._ctx.bus.publish("ace.job.finished",
                              {"job_id": job_id, "status": status.value})

    def _run(self, job_id: str, request: dict, tctx) -> dict:
        token = tctx.token
        if not self._allowed():
            self._finish(job_id, JobStatus.CANCELLED,
                         "право отозвано, пока задача ждала очереди")
            return {"job_id": job_id, "status": "cancelled"}
        with self._lock:
            job = self._ctx.storage.job_get(job_id)
            if job is None or job.status in FINAL:
                return {"job_id": job_id, "status": "gone"}
            job.status, job.updated_at = JobStatus.RUNNING, to_iso(utc_now())
            self._ctx.storage.job_save(job)
        revoked = []

        def on_chunk(_chunk):
            if not token.cancelled and not self._allowed():
                revoked.append(True)
                token.cancel()

        try:
            result = self._chat.chat(
                request["prompt"], system=request["system"],
                use_memory=request["use_memory"],
                max_tokens=request["max_tokens"],
                temperature=request["temperature"], seed=request["seed"],
                on_chunk=on_chunk, token=token)
        except Error as exc:
            self._finish(job_id, JobStatus.FAILED, exc.message)
            raise
        except Exception as exc:  # noqa: BLE001 — запись не остаётся в running
            self._finish(job_id, JobStatus.FAILED, type(exc).__name__)
            raise
        provenance = dict(result.get("provenance") or {})
        provenance.update(seed=request["seed"], source="dkp-ace", external=False)
        if revoked:
            self._finish(job_id, JobStatus.CANCELLED,
                         "право inference.generate отозвано во время генерации",
                         provenance=provenance)
        elif result.get("cancelled") or token.cancelled:
            self._finish(job_id, JobStatus.CANCELLED, "отменено",
                         provenance=provenance)
        else:
            answer = result["answer"]
            self._finish(job_id, JobStatus.COMPLETED, artifacts=[{
                "kind": "answer", "content": answer,
                "sha256": hashlib.sha256(answer.encode("utf-8")).hexdigest()}],
                provenance=provenance)
        return {"job_id": job_id}

    # -- сверка, чтение, отмена ----------------------------------------------------------

    def reconcile(self) -> int:
        """Записи pending/running, у которых задача планировщика уже завершилась или неизвестна
        (DKP OS перезапущен), получают итоговый статус. Возвращает число исправленных записей."""
        port = getattr(self._ctx.host, "tasks", None)
        fixed = 0
        for job in self._ctx.storage.jobs(limit=1000):
            if job is None or job.job_type != JOB_TYPE or job.status in FINAL:
                continue
            task_id = job.provenance.get("task_id", "")
            state = None
            try:
                state = port.status(task_id).state if port and task_id else None
            except Exception:  # noqa: BLE001 — задача неизвестна планировщику
                state = None
            if state is None and port is not None and not task_id:
                continue              # постановка ещё не завершилась
            if state is None:
                self._finish(job.job_id, JobStatus.FAILED,
                             "задача прервана: планировщик DKP OS её не знает "
                             "(перезапуск или отключение DKP-ACE)")
            elif state in ("cancelled", "budget_exceeded"):
                self._finish(job.job_id, JobStatus.CANCELLED,
                             "отменено до запуска" if job.status == JobStatus.PENDING
                             else state)
            elif state in ("failed", "done"):
                self._finish(job.job_id, JobStatus.FAILED,
                             "задача завершилась без итога")
            else:
                continue
            fixed += 1
        return fixed

    def _owned(self, owner: str, job_id: str) -> JobRecord:
        job = self._ctx.storage.job_get(str(job_id))
        if job is None or job.job_type != JOB_TYPE or \
                (job.subject != owner and owner != USER_OWNER):
            raise Error(ErrorCode.NOT_FOUND, "Задача не найдена")
        return job

    def status(self, owner: str, job_id: str, consume: bool = False) -> dict:
        # результат своей задачи — часть права на постановку (локальная политика ACE)
        self._ctx.authorize("jobs.submit", "jobs:*")
        self.reconcile()
        job = self._owned(owner, job_id)
        answer = next((a.get("content", "") for a in job.artifacts
                       if a.get("kind") == "answer"), None)
        out = {"job_id": job.job_id, "status": job.status.value,
               "message": job.message, "answer": answer,
               "provenance": {k: v for k, v in job.provenance.items()
                              if isinstance(v, (str, int, float, bool)) or v is None},
               "created_at": job.created_at, "updated_at": job.updated_at}
        if consume and job.status in FINAL and job.subject != USER_OWNER:
            with self._lock:            # результат другой подсистемы выдаётся один раз
                job.artifacts, job.payload = [], {}
                job.message = (job.message + " (выдано владельцу)").strip()
                self._ctx.storage.job_save(job)
        return out

    def cancel(self, owner: str, job_id: str) -> dict:
        self._ctx.authorize("jobs.cancel", "jobs:*")
        job = self._owned(owner, job_id)
        if job.status in FINAL:
            return {"job_id": job.job_id, "status": job.status.value}
        port = getattr(self._ctx.host, "tasks", None)
        task_id = job.provenance.get("task_id", "")
        if port is not None and task_id:
            port.cancel(task_id)
        self.reconcile()
        return {"job_id": job.job_id,
                "status": self._ctx.storage.job_get(job.job_id).status.value}

    def cancel_all(self) -> int:
        """Остановка всей активности ACE: все его задачи в планировщике DKP OS."""
        port = getattr(self._ctx.host, "tasks", None)
        count = 0
        for job in self._ctx.storage.jobs(limit=1000):
            if job is None or job.job_type != JOB_TYPE or job.status in FINAL:
                continue
            task_id = job.provenance.get("task_id", "")
            if port is not None and task_id:
                try:
                    count += bool(port.cancel(task_id))
                except Exception:  # noqa: BLE001 — остановка не падает
                    pass
        self.reconcile()
        return count
