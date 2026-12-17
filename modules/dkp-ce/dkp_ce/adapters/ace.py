# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Адаптеры провайдеров ACE (ТЗ §6 — контракт интеграции).

Три реализации:
* ``NullACEProvider`` — честная недоступность: capabilities пуст, submit
  возвращает явный отказ (ACE_UNAVAILABLE). Никакой имитации автономного ИИ
  и никакого скрытого облачного fallback (ТЗ §1, §6);
* ``ManualACEProvider`` — детерминированный ручной провайдер: пользователь
  сам вставляет/импортирует артефакты (спецификация, патч, тесты); провайдер
  фиксирует их как предложенные (proposed) с явным provenance
  ``deterministic=true`` — это ручной помощник, а не вывод модели;
* ``HTTPACEProvider`` — настраиваемый адаптер реального провайдера: URL и
  токен задаются пользователем явно (ключи НЕ поставляются, НЕ логируются);
  если конечная точка не настроена — недоступность, без подделки API.

Все результаты — ПРЕДЛОЖЕННЫЕ артефакты + provenance, а не разрешение их
применять: пользователь отдельно утверждает спеку, исполнение в песочнице и
публикацию (ТЗ §6). Вывод модели трактуется как недоверенные данные.
"""
from __future__ import annotations

import threading
import uuid
from typing import Optional

from dkp_ce.domain.errors import DomainErrorCode, Error
from dkp_ce.domain.model import JobStatus, new_id, sha256_hex, to_iso, utc_now
from dkp_ce.ports import (ACEJobRequest, ACEJobResult, ACEJobStatus, ACEJobType,
                          ACEProvider)

# Коды статусов ACE-заданий (контракт v1)
PENDING = "pending"
RUNNING = "running"
COMPLETED = "completed"
FAILED = "failed"
CANCELLED = "cancelled"
REJECTED = "rejected"


def _validate_job_request(request: ACEJobRequest) -> None:
    if request.job_type not in ACEJobType.ALL:
        raise Error(DomainErrorCode.INVALID_SCHEMA, f"Неизвестный тип задания ACE: {request.job_type}")
    if request.expiry_seconds <= 0 or request.expiry_seconds > 3600:
        raise Error(DomainErrorCode.INVALID_SCHEMA, "expiry_seconds: 1..3600")
    if request.network and "network" not in request.allowed_tools:
        # сеть для задания ACE должна быть явно в allowed_tools
        raise Error(DomainErrorCode.INVALID_SCHEMA,
                    "network=true требует явного 'network' в allowed_tools")


class NullACEProvider(ACEProvider):
    """Провайдер «ACE отсутствует». Честно сообщает о недоступности."""

    def capabilities(self) -> dict:
        return {"provider": "null", "available": False,
                "job_types": [],
                "message": "ACE не настроен. Доступны ручные формы и импорт патча."}

    def submit(self, request: ACEJobRequest) -> str:
        _validate_job_request(request)
        raise Error(DomainErrorCode.ACE_UNAVAILABLE,
                    "Провайдер ACE недоступен (null provider). "
                    "Включите ручной режим или настройте реальный провайдер.")

    def status(self, job_id: str) -> ACEJobStatus:
        return ACEJobStatus(job_id=job_id, status=FAILED,
                            message="Провайдер ACE недоступен")

    def cancel(self, job_id: str) -> bool:
        return False

    def result(self, job_id: str) -> ACEJobResult:
        return ACEJobResult(job_id=job_id, status=FAILED,
                            message="Провайдер ACE недоступен")


class ManualACEProvider(ACEProvider):
    """Ручной провайдер: детерминированные ручные помощники.

    Пользователь (или тест) предоставляет содержимое артефактов через
    ``provide_artifact``; ``submit`` возвращает идентификатор «задания»,
    результат которого — предложенные артефакты с provenance
    (deterministic=true, model="human"). Это НЕ вывод модели.
    """

    def __init__(self):
        self._jobs: dict[str, dict] = {}
        self._provided: dict[str, list[dict]] = {}
        self._lock = threading.RLock()

    def capabilities(self) -> dict:
        return {"provider": "manual", "available": True,
                "job_types": list(ACEJobType.ALL),
                "deterministic": True,
                "message": "Ручной режим: артефакты предоставляются человеком."}

    def provide_artifact(self, job_type: str, artifact: dict) -> None:
        """Пользователь предоставил артефакт вручную (форма/импорт)."""
        if job_type not in ACEJobType.ALL:
            raise Error(DomainErrorCode.INVALID_SCHEMA, f"Неизвестный тип: {job_type}")
        if not isinstance(artifact, dict) or not artifact:
            raise Error(DomainErrorCode.INVALID_SCHEMA, "Артефакт должен быть непустым объектом")
        with self._lock:
            self._provided.setdefault(job_type, []).append(artifact)

    def submit(self, request: ACEJobRequest) -> str:
        _validate_job_request(request)
        job_id = new_id()
        with self._lock:
            self._jobs[job_id] = {
                "request": request,
                "status": PENDING,
                "created_at": to_iso(utc_now()),
            }
        return job_id

    def status(self, job_id: str) -> ACEJobStatus:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise Error(DomainErrorCode.NOT_FOUND, f"Задание ACE не найдено: {job_id}")
            return ACEJobStatus(job_id=job_id, status=job["status"],
                                message="Ожидает ручного ввода" if job["status"] == PENDING else "")

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return False
            if job["status"] in (PENDING, RUNNING):
                job["status"] = CANCELLED
                return True
            return False

    def complete_manually(self, job_id: str, artifacts: list[dict]) -> None:
        """Человек завершил задание вручную, предоставив артефакты."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise Error(DomainErrorCode.NOT_FOUND, f"Задание ACE не найдено: {job_id}")
            if job["status"] == CANCELLED:
                raise Error(DomainErrorCode.INVALID_STATE, "Задание уже отменено")
            job["status"] = COMPLETED
            job["artifacts"] = artifacts

    def result(self, job_id: str) -> ACEJobResult:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise Error(DomainErrorCode.NOT_FOUND, f"Задание ACE не найдено: {job_id}")
            if job["status"] != COMPLETED:
                return ACEJobResult(job_id=job_id, status=job["status"],
                                     message=f"Задание ещё не завершено вручную ({job['status']})")
            artifacts = []
            for artifact in job.get("artifacts", []):
                content = artifact.get("content", "")
                artifacts.append({
                    "kind": artifact.get("kind", "text"),
                    "content": content,
                    "hash": sha256_hex(content.encode("utf-8")) if isinstance(content, str)
                            else "",
                })
            return ACEJobResult(
                job_id=job_id, status=COMPLETED, artifacts=artifacts,
                provenance={"provider": "manual", "model": "human",
                            "deterministic": True,
                            "note": "Артефакты предоставлены человеком вручную, "
                                    "не выводом модели"})


class HTTPACEProvider(ACEProvider):
    """Настраиваемый адаптер реального ACE-провайдера по HTTP.

    Протокол соответствует контракту v1 (см. contracts/v1/ace_protocol.json):
    POST {base}/jobs (submit), GET {base}/jobs/{id} (status),
    GET {base}/jobs/{id}/result, POST {base}/jobs/{id}/cancel,
    GET {base}/capabilities. Токен передаётся в Authorization: Bearer,
    НЕ логируется и не входит в сообщения об ошибках.

    Никаких встроенных ключей и облачного fallback: если ``base_url`` не
    задан или недоступен — операции возвращают ACE_UNAVAILABLE. Это
    реальный клиент контракта, а не фиктивная имитация ответов.
    """

    def __init__(self, base_url: str, token: str = "", timeout_seconds: int = 30):
        if not base_url:
            raise Error(DomainErrorCode.INVALID_SCHEMA,
                        "HTTP-провайдер ACE требует явный base_url")
        self._base = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout_seconds
        self._jobs: dict[str, str] = {}  # локальный job_id -> удалённый job_id

    # -- HTTP ----------------------------------------------------------------

    def _request(self, method: str, path: str, payload: Optional[dict] = None) -> dict:
        try:
            import urllib.request
            import urllib.error
            import json as _json
            url = self._base + path
            data = _json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload else None
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("Content-Type", "application/json")
            if self._token:
                req.add_header("Authorization", f"Bearer {self._token}")
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                body = resp.read()
                return _json.loads(body.decode("utf-8")) if body else {}
        except urllib.error.HTTPError as exc:
            # тело ошибки читаем, но без токена в сообщении
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                detail = ""
            raise Error(DomainErrorCode.ACE_UNAVAILABLE,
                        f"ACE-провайдер вернул HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            raise Error(DomainErrorCode.ACE_UNAVAILABLE,
                        f"ACE-провайдер недоступен: {type(exc).__name__}") from exc

    # -- контракт -------------------------------------------------------------

    def capabilities(self) -> dict:
        try:
            caps = self._request("GET", "/capabilities")
            caps.setdefault("provider", "http")
            caps.setdefault("available", True)
            return caps
        except Error as exc:
            return {"provider": "http", "available": False,
                    "message": exc.message}

    def submit(self, request: ACEJobRequest) -> str:
        _validate_job_request(request)
        body = {
            "job_type": request.job_type,
            "payload": request.payload,
            "scope": {
                "allowed_workspace_paths": request.allowed_workspace_paths,
                "network": request.network,
                "allowed_tools": request.allowed_tools,
                "expiry_seconds": request.expiry_seconds,
            },
            "budget": request.budget,
        }
        response = self._request("POST", "/jobs", body)
        remote_id = str(response.get("job_id", ""))
        if not remote_id:
            raise Error(DomainErrorCode.INVALID_SCHEMA,
                        "ACE-провайдер не вернул job_id")
        local_id = new_id()
        self._jobs[local_id] = remote_id
        return local_id

    def _map_remote(self, job_id: str) -> str:
        remote = self._jobs.get(job_id)
        if remote is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Задание ACE не найдено: {job_id}")
        return remote

    def status(self, job_id: str) -> ACEJobStatus:
        remote = self._map_remote(job_id)
        response = self._request("GET", f"/jobs/{remote}")
        status = str(response.get("status", FAILED))
        if status not in (PENDING, RUNNING, COMPLETED, FAILED, CANCELLED, REJECTED):
            status = FAILED
        return ACEJobStatus(job_id=job_id, status=status,
                            message=str(response.get("message", "")),
                            progress=float(response.get("progress", 0.0)))

    def cancel(self, job_id: str) -> bool:
        remote = self._map_remote(job_id)
        response = self._request("POST", f"/jobs/{remote}/cancel", {})
        return bool(response.get("cancelled", False))

    def result(self, job_id: str) -> ACEJobResult:
        remote = self._map_remote(job_id)
        response = self._request("GET", f"/jobs/{remote}/result")
        artifacts = []
        for art in response.get("artifacts", []):
            content = art.get("content", "")
            artifacts.append({
                "kind": art.get("kind", "text"),
                "content": content,
                "hash": art.get("hash") or (
                    sha256_hex(content.encode("utf-8")) if isinstance(content, str) else ""),
            })
        return ACEJobResult(
            job_id=job_id,
            status=str(response.get("status", FAILED)),
            artifacts=artifacts,
            provenance=dict(response.get("provenance", {})),
            message=str(response.get("message", "")))


class DkpOsACEProvider(ACEProvider):
    """DKP-ACE через DKP OS (S-25 §8.4 «ИИ через DKP OS», §9 общий диспетчер, §10 сценарий B).

    Задание — команда хоста ``ace.task``: вычисление идёт задачей общего планировщика DKP OS на движках этого
    компьютера (сети нет), её видно в списке задач и останавливает «Остановить всю ИИ-активность». Результат —
    ``ace.task_status`` с ``consume``: ACE выдаёт его один раз и только DKP-CE, текст запроса у ACE не
    хранится. DKP-ACE не включена или право ``command.exec`` не одобрено — честная недоступность."""

    SYSTEM = ("Ты помогаешь участнику выполнить задачу сообщества. Ответ — предложение для человека: "
              "он сам проверяет и решает, применять ли его. Ответ не подтверждает выполнение критерия.")
    HINTS = {
        "draft_spec": "Приведи пример, как проверить выполнение задачи.",
        "explain": "Объясни, что требует критерий и как проверить его выполнение.",
        "split_task": "Разбей работу по критерию на небольшие проверяемые шаги.",
        "propose_patch": "Предложи, какие изменения в коде могут выполнить критерий.",
        "propose_tests": "Предложи независимую проверку критерия.",
        "translate": "Переведи текст задачи.",
        "candidate_skill": "Опиши приём работы, который можно сохранить как навык.",
    }

    def __init__(self, commands):
        self._commands = commands

    def capabilities(self) -> dict:
        try:
            ok = self._commands is not None and self._commands.get("ace.task") is not None
        except Exception:  # noqa: BLE001 — порт закрыт (модуль отключается)
            ok = False
        return {"provider": "dkp-os", "available": ok, "network": False,
                "job_types": list(ACEJobType.ALL) if ok else [],
                "message": "" if ok else "DKP-ACE не включена в DKP OS: помощь ИИ недоступна"}

    def _call(self, command_id: str, params: dict) -> dict:
        try:
            return self._commands.execute(command_id, params)
        except Exception as exc:  # noqa: BLE001 — отказ DKP OS (права, ACE отключена)
            raise Error(DomainErrorCode.ACE_UNAVAILABLE,
                        f"DKP OS: {getattr(exc, 'message', '') or exc}") from None

    def _prompt(self, request: ACEJobRequest) -> str:
        p = request.payload or {}
        lines = [self.HINTS.get(request.job_type, ""),
                 f"Задача: {str(p.get('objective', ''))[:2000]}"]
        if p.get("criterion"):
            lines.append(f"Критерий {p.get('criterion_id', '')}: {str(p['criterion'])[:2000]}")
        return "\n".join(line for line in lines if line.strip())

    def submit(self, request: ACEJobRequest) -> str:
        _validate_job_request(request)
        if request.network:
            raise Error(DomainErrorCode.ACE_UNAVAILABLE, "Сеть для заданий ИИ через DKP OS не выдаётся")
        if not self.capabilities()["available"]:
            raise Error(DomainErrorCode.ACE_UNAVAILABLE, "DKP-ACE не включена в DKP OS")
        r = self._call("ace.task", {"prompt": self._prompt(request), "system": self.SYSTEM, "max_tokens": 384,
                                    "seed": 0, "wall_seconds": float(request.expiry_seconds)})
        return str(r["job_id"])

    def status(self, job_id: str) -> ACEJobStatus:
        s = self._call("ace.task_status", {"job_id": job_id})
        final = s["status"] in (COMPLETED, FAILED, CANCELLED, REJECTED)
        return ACEJobStatus(job_id=job_id, status=s["status"], message=s.get("message", ""),
                            progress=1.0 if final else 0.0)

    def cancel(self, job_id: str) -> bool:
        return self._call("ace.task_cancel", {"job_id": job_id})["status"] == CANCELLED

    def result(self, job_id: str) -> ACEJobResult:
        s = self._call("ace.task_status", {"job_id": job_id, "consume": True})
        answer = s.get("answer") or ""
        artifacts = [{"kind": "text", "content": answer, "hash": sha256_hex(answer.encode("utf-8"))}] if answer else []
        provenance = dict(s.get("provenance") or {}, provider="dkp-os/dkp-ace")
        return ACEJobResult(job_id=job_id, status=s["status"], artifacts=artifacts, provenance=provenance,
                            message=s.get("message", ""))


class ACEProviderRouter:
    """Маршрутизатор провайдеров: null по умолчанию; ручной и HTTP — по настройке.

    Порядок: если настроен HTTP и доступен — HTTP; иначе Manual (если включён);
    иначе Null. Скрытого переключения на облако нет: HTTP выбирается только
    явной настройкой пользователя.
    """

    def __init__(self, http_provider: Optional[HTTPACEProvider] = None,
                 manual_provider: Optional[ManualACEProvider] = None,
                 host_provider: Optional["DkpOsACEProvider"] = None):
        self._host = host_provider     # DKP OS: ИИ только через DKP OS (S-25 §8.4)
        self._http = http_provider
        self._manual = manual_provider
        self._active = "null"

    @property
    def active_provider_name(self) -> str:
        return self._active

    def _select(self) -> ACEProvider:
        if self._host is not None and self._host.capabilities().get("available"):
            self._active = "dkp-os"
            return self._host
        if self._http is not None:
            self._active = "http"
            return self._http
        if self._manual is not None:
            self._active = "manual"
            return self._manual
        self._active = "null"
        return NullACEProvider()

    # -- делегирование контракта ----------------------------------------------

    def capabilities(self) -> dict:
        return self._select().capabilities()

    def submit(self, request: ACEJobRequest) -> str:
        return self._select().submit(request)

    def status(self, job_id: str) -> ACEJobStatus:
        return self._select().status(job_id)

    def cancel(self, job_id: str) -> bool:
        return self._select().cancel(job_id)

    def result(self, job_id: str) -> ACEJobResult:
        return self._select().result(job_id)
