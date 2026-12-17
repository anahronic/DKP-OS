# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP-клиент Community Hub (ТЗ §7; DEV-002: восстановление соединения).

Свойства:
* только стандартная библиотека (urllib), без скрытых зависимостей;
* токен — Bearer; НЕ логируется и не попадает в сообщения об ошибках;
* таймаут на все запросы; ошибки — машинные коды (HUB_UNAVAILABLE и т.п.);
* восстановление соединения: при обрыве сети/таймауте/502-504 запрос
  повторяется с экспоненциальной задержкой (``max_retries``); ответы
  клиента (4xx: конфликт, лимит, авторизация) повторами НЕ «забиваются»;
* без реального сервера клиент честно сообщает недоступность — офлайн-режим
  не показывает выдуманные сетевые данные (ТЗ §3);
* URL хаба задаётся явно настройкой (никакого hardcoded public URL).

DKP OS (CE-F06, CE-F17, CE-F20):
* только HTTPS; HTTP — лишь для адреса этого компьютера (loopback: разработка и тесты);
* перенаправление на другой адрес (схема, хост или порт) — отказ: токен не уходит чужому серверу;
* ответы — с пределом объёма (JSON — ``MAX_RESPONSE_BYTES``, пакет навыка — ``MAX_PACKAGE_BYTES``);
* автоматический повтор — только безопасных запросов (GET) и запросов с ``Idempotency-Key``: повтор
  остальных мог бы выполнить действие на Hub дважды.
"""
from __future__ import annotations

import ipaddress
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from dkp_ce.domain.errors import DomainErrorCode, Error

MAX_BODY_BYTES = 10 * 1024 * 1024
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_PACKAGE_BYTES = 50 * 1024 * 1024
# HTTP-коды, при которых запрос повторяется (сервер временно недоступен):
# шлюз/прокси недоступен, обслуживание, таймаут шлюза.
RETRYABLE_STATUS = frozenset({502, 503, 504})


def _origin(url: str) -> tuple:
    p = urllib.parse.urlsplit(url)
    return (p.scheme.lower(), (p.hostname or "").lower(),
            p.port or (443 if p.scheme.lower() == "https" else 80))


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_hub_url(base_url: str) -> str:
    """URL Hub: ``https://…`` или ``http://`` только для loopback; без учётных данных в адресе."""
    p = urllib.parse.urlsplit(base_url or "")
    scheme, host = p.scheme.lower(), (p.hostname or "").lower()
    if scheme not in ("http", "https") or not host:
        raise Error(DomainErrorCode.INVALID_SCHEMA, "URL Hub должен начинаться с https://")
    if p.username or p.password:
        raise Error(DomainErrorCode.INVALID_SCHEMA, "учётные данные в URL Hub не допускаются")
    if scheme == "http" and not _loopback(host):
        raise Error(DomainErrorCode.INVALID_SCHEMA,
                    "Hub — только по HTTPS (HTTP допустим лишь для адреса этого компьютера)")
    return base_url.rstrip("/")


class _SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    """Перенаправление только в пределах того же адреса Hub (иначе токен ушёл бы другому серверу)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if _origin(newurl) != _origin(req.full_url):
            raise urllib.error.HTTPError(req.full_url, code, "перенаправление на другой адрес отклонено",
                                         headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SameOriginRedirects)


def _read_limited(resp, limit: int) -> bytes:
    length = resp.headers.get("Content-Length")
    if length and length.isdigit() and int(length) > limit:
        raise Error(DomainErrorCode.INVALID_SCHEMA, f"ответ Hub больше {limit} байт")
    body = resp.read(limit + 1)
    if len(body) > limit:
        raise Error(DomainErrorCode.INVALID_SCHEMA, f"ответ Hub больше {limit} байт")
    return body


class HubHTTPClient:
    """Клиент Hub API v1 (см. contracts/v1/hub_api.md и docs/API.md)."""

    def __init__(self, base_url: str, token: str = "", timeout_seconds: int = 20,
                 max_retries: int = 2, retry_base_delay: float = 0.5):
        if not base_url:
            raise Error(DomainErrorCode.INVALID_SCHEMA, "base_url обязателен")
        self._base = check_hub_url(base_url)
        self._token = token
        self._timeout = timeout_seconds
        # восстановление соединения: 0 — без повторов (немедленная ошибка)
        self._max_retries = max(0, int(max_retries))
        self._retry_base_delay = max(0.0, float(retry_base_delay))

    @property
    def base_url(self) -> str:
        return self._base

    @property
    def max_retries(self) -> int:
        return self._max_retries

    # -- транспорт ------------------------------------------------------------

    def _request(self, method: str, path: str, payload: Optional[dict] = None,
                 query: Optional[dict] = None,
                 idempotency_key: str = "") -> dict:
        url = self._base + path
        if query:
            query = {k: v for k, v in query.items() if v not in (None, "", [])}
            if query:
                url += "?" + urllib.parse.urlencode(query)
        data = None
        if payload is not None:
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if len(encoded) > MAX_BODY_BYTES:
                raise Error(DomainErrorCode.INVALID_SCHEMA,
                            f"Тело запроса превышает {MAX_BODY_BYTES} байт")
            data = encoded
        # повтор — только безопасного запроса или запроса с ключом идемпотентности (CE-F20)
        attempts = self._max_retries + 1 if (method == "GET" or idempotency_key) else 1
        last_error: Optional[Error] = None
        for attempt in range(attempts):
            if attempt:
                # экспоненциальная задержка: 0.5с, 1с, 2с... (без «шторма»)
                time.sleep(min(self._retry_base_delay * (2 ** (attempt - 1)), 8.0))
            try:
                return self._request_once(method, url, data, idempotency_key)
            except Error as exc:
                retryable = exc.code in (DomainErrorCode.HUB_UNAVAILABLE,
                                         DomainErrorCode.TIMEOUT)
                if retryable and attempt < attempts - 1:
                    last_error = exc
                    continue
                raise
        raise last_error or Error(DomainErrorCode.HUB_UNAVAILABLE,
                                  "Hub недоступен")

    def _request_once(self, method: str, url: str, data: Optional[bytes],
                      idempotency_key: str) -> dict:
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if idempotency_key:
            # мутации Hub требуют заголовок Idempotency-Key (docs/API.md)
            req.add_header("Idempotency-Key", idempotency_key[:128])
        if self._token:
            req.add_header("Authorization", f"Bearer {self._token}")
        try:
            with _OPENER.open(req, timeout=self._timeout) as resp:
                body = _read_limited(resp, MAX_RESPONSE_BYTES)
                return json.loads(body.decode("utf-8")) if body else {}
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            if exc.code == 409:
                raise Error(DomainErrorCode.HUB_CONFLICT,
                            f"Конфликт с Hub (HTTP 409): {detail}") from exc
            if exc.code == 429:
                raise Error(DomainErrorCode.HUB_RATE_LIMITED,
                            "Hub ограничил частоту запросов (HTTP 429)") from exc
            if exc.code in RETRYABLE_STATUS:
                raise Error(DomainErrorCode.HUB_UNAVAILABLE,
                            f"Hub временно недоступен (HTTP {exc.code})") from exc
            raise Error(DomainErrorCode.HUB_UNAVAILABLE,
                        f"Hub вернул HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise Error(DomainErrorCode.HUB_UNAVAILABLE,
                        f"Hub недоступен: {getattr(exc, 'reason', exc)}") from exc
        except TimeoutError as exc:
            raise Error(DomainErrorCode.TIMEOUT, "Таймаут запроса к Hub") from exc
        except json.JSONDecodeError as exc:
            raise Error(DomainErrorCode.HUB_UNAVAILABLE,
                        f"Hub вернул некорректный JSON: {exc}") from exc

    def _request_bytes(self, method: str, path: str) -> bytes:
        """Скачать бинарное содержимое (пакет навыка)."""
        req = urllib.request.Request(self._base + path, method=method)
        req.add_header("Accept", "application/json, application/zip")
        if self._token:
            req.add_header("Authorization", f"Bearer {self._token}")
        try:
            with _OPENER.open(req, timeout=self._timeout) as resp:
                return _read_limited(resp, MAX_PACKAGE_BYTES)
        except urllib.error.HTTPError as exc:
            raise Error(DomainErrorCode.HUB_UNAVAILABLE,
                        f"Hub вернул HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise Error(DomainErrorCode.HUB_UNAVAILABLE,
                        f"Hub недоступен: {getattr(exc, 'reason', exc)}") from exc
        except TimeoutError as exc:
            raise Error(DomainErrorCode.TIMEOUT, "Таймаут запроса к Hub") from exc

    # -- endpoints (ТЗ §7; DEV-002) ---------------------------------------------

    def health(self) -> dict:
        return self._request("GET", "/api/v1/health")

    def version(self) -> dict:
        return self._request("GET", "/api/v1/version")

    def connection_state(self) -> dict:
        """Быстрая проверка соединения (короткий таймаут, без повторов).

        Возвращает {available, status, hub_version, reason} — для
        индикатора соединения в UI; ошибки не бросает.
        """
        saved_timeout, saved_retries = self._timeout, self._max_retries
        self._timeout, self._max_retries = 5, 0
        try:
            health = self._request("GET", "/api/v1/health")
            info = self._request("GET", "/api/v1/version")
            return {"available": True, "status": health.get("status", "unknown"),
                    "hub_version": info.get("hub_version", ""),
                    "policy_version": info.get("policy_version", ""),
                    "reason": ""}
        except Error as exc:
            return {"available": False, "status": "unreachable",
                    "hub_version": "", "reason": exc.message}
        finally:
            self._timeout, self._max_retries = saved_timeout, saved_retries

    def register(self, username: str, password: str,
                 idempotency_key: str = "") -> dict:
        return self._request("POST", "/api/v1/auth/register",
                             payload={"username": username,
                                      "password": password},
                             idempotency_key=idempotency_key
                             or f"register:{username}")

    def login(self, username: str, password: str) -> dict:
        return self._request("POST", "/api/v1/auth/login",
                             payload={"username": username,
                                      "password": password})

    def search_tasks(self, q: str = "", module: str = "", language: str = "",
                     risk_class: str = "", page: int = 1,
                     page_size: int = 20) -> dict:
        """Поиск и фильтрация задач каталога Hub (q — подстрока заголовка)."""
        return self._request("GET", "/api/v1/tasks",
                             query={"q": q, "module": module,
                                    "language": language,
                                    "risk_class": risk_class,
                                    "page": page, "page_size": page_size})

    def get_task(self, task_id: str) -> dict:
        return self._request("GET", f"/api/v1/tasks/{urllib.parse.quote(task_id)}")

    @staticmethod
    def _wrapped(payload: dict, key: str) -> dict:
        """Плоский payload → обёртка ``{key: payload}``; уже обёрнутый
        (v0.1.0) — без двойной обёртки."""
        inner = payload.get(key)
        if isinstance(inner, dict):
            return payload
        return {key: payload}

    def publish_task(self, task: dict, idempotency_key: str) -> dict:
        return self._request("POST", "/api/v1/tasks",
                             payload=self._wrapped(task, "task"),
                             idempotency_key=idempotency_key)

    def task_history(self, task_id: str, page: int = 1,
                     page_size: int = 50) -> dict:
        """История изменений задачи (события + версии вкладов)."""
        return self._request("GET",
                             f"/api/v1/tasks/{urllib.parse.quote(task_id)}/history",
                             query={"page": page, "page_size": page_size})

    def submit_contribution(self, contribution: dict, idempotency_key: str) -> dict:
        return self._request("POST", "/api/v1/contributions",
                             payload=self._wrapped(contribution, "contribution"),
                             idempotency_key=idempotency_key)

    def get_contribution(self, contribution_id: str) -> dict:
        return self._request("GET",
                             f"/api/v1/contributions/{urllib.parse.quote(contribution_id)}")

    def list_contributions(self, task_id: str = "", state: str = "",
                           mine: bool = False, page: int = 1,
                           page_size: int = 20) -> dict:
        """Список вкладов Hub: фильтры по задаче/состоянию; mine — только свои."""
        return self._request("GET", "/api/v1/contributions",
                             query={"task_id": task_id, "state": state,
                                    "mine": "true" if mine else "false",
                                    "page": page, "page_size": page_size})

    def contribution_history(self, contribution_id: str, page: int = 1,
                              page_size: int = 50) -> dict:
        """История изменений вклада: события, версии, ревью, доказательства."""
        return self._request(
            "GET",
            f"/api/v1/contributions/{urllib.parse.quote(contribution_id)}/history",
            query={"page": page, "page_size": page_size})

    def submit_review(self, review: dict, idempotency_key: str) -> dict:
        return self._request("POST", "/api/v1/reviews",
                             payload=self._wrapped(review, "review"),
                             idempotency_key=idempotency_key)

    def list_reviews(self, contribution_id: str) -> dict:
        return self._request("GET",
                             f"/api/v1/reviews/{urllib.parse.quote(contribution_id)}")

    def list_discussions(self, task_id: Optional[str] = None,
                         contribution_id: Optional[str] = None,
                         page: int = 1, page_size: int = 20) -> dict:
        """Обсуждения: лента постов; фильтр по задаче/вкладу."""
        return self._request("GET", "/api/v1/discussions",
                             query={"task_id": task_id,
                                    "contribution_id": contribution_id,
                                    "page": page, "page_size": page_size})

    def post_discussion(self, body: dict, idempotency_key: str) -> dict:
        return self._request("POST", "/api/v1/discussions",
                             payload=self._wrapped(body, "post"),
                             idempotency_key=idempotency_key)

    def submit_report(self, report: dict, idempotency_key: str) -> dict:
        return self._request("POST", "/api/v1/reports",
                             payload=self._wrapped(report, "report"),
                             idempotency_key=idempotency_key)

    def list_reports(self, status: str = "open", page: int = 1,
                     page_size: int = 20) -> dict:
        """Очередь жалоб (модератор)."""
        return self._request("GET", "/api/v1/reports",
                             query={"status_filter": status, "page": page,
                                    "page_size": page_size})

    def get_report(self, report_id: str) -> dict:
        return self._request("GET",
                             f"/api/v1/reports/{urllib.parse.quote(report_id)}")

    def resolve_report(self, report_id: str, resolution: str,
                       action: str = "") -> dict:
        return self._request("POST",
                             f"/api/v1/reports/{urllib.parse.quote(report_id)}/resolve",
                             payload={"resolution": resolution, "action": action})

    def search_skills(self, q: str = "", tag: str = "", state: str = "active",
                      latest_only: bool = True, page: int = 1,
                      page_size: int = 20) -> dict:
        """Каталог навыков Hub: поиск (q), фильтр по тегу/состоянию."""
        return self._request("GET", "/api/v1/skills",
                             query={"q": q, "tag": tag, "state": state,
                                    "latest_only": "true" if latest_only else "false",
                                    "page": page, "page_size": page_size})

    def list_skills(self) -> dict:
        return self._request("GET", "/api/v1/skills",
                             query={"page_size": 100, "latest_only": "true"})

    def get_skill(self, skill_id: str) -> dict:
        return self._request("GET", f"/api/v1/skills/{urllib.parse.quote(skill_id)}")

    def skill_versions(self, skill_id: str) -> dict:
        """История версий навыка (lineage, включая происхождение)."""
        return self._request("GET",
                             f"/api/v1/skills/{urllib.parse.quote(skill_id)}/versions")

    def download_skill_package(self, skill_id: str) -> bytes:
        """Скачать пакет навыка (zip) для импорта в другой экземпляр."""
        return self._request_bytes(
            "GET", f"/api/v1/skills/{urllib.parse.quote(skill_id)}/package")

    def publish_skill(self, skill: dict, idempotency_key: str) -> dict:
        return self._request("POST", "/api/v1/skills",
                             payload=self._wrapped(skill, "skill"),
                             idempotency_key=idempotency_key)

    def publish_skill_version(self, skill_id: str, skill: dict,
                               idempotency_key: str) -> dict:
        return self._request(
            "POST", f"/api/v1/skills/{urllib.parse.quote(skill_id)}/versions",
            payload={"skill": skill}, idempotency_key=idempotency_key)

    def revoke_skill(self, skill_id: str, reason: str) -> dict:
        return self._request(
            "POST", f"/api/v1/skills/{urllib.parse.quote(skill_id)}/revoke",
            payload={"reason": reason})

    def list_notifications(self, unread_only: bool = False, page: int = 1,
                           page_size: int = 20) -> dict:
        """Уведомления о состоянии вкладов/ревью/модерации/навыков."""
        return self._request("GET", "/api/v1/notifications",
                             query={"unread_only": "true" if unread_only else "false",
                                    "page": page, "page_size": page_size})

    def mark_notifications_read(self, notification_ids: Optional[list] = None,
                                read_all: bool = False) -> dict:
        payload: dict = {}
        if read_all:
            payload["notification_ids"] = []
        elif notification_ids:
            payload["notification_ids"] = list(notification_ids)
        return self._request("POST", "/api/v1/notifications/read",
                             payload=payload)

    def export_my_data(self) -> dict:
        return self._request("GET", "/api/v1/users/me/export")

    def pull_feed(self, since: str, page: int = 1, page_size: int = 50) -> dict:
        return self._request("GET", "/api/v1/sync/feed",
                             query={"since": since, "page": page,
                                    "page_size": page_size})


class NullHubClient:
    """Офлайн-режим: сеть выключена. Никаких выдуманных сетевых данных (ТЗ §3)."""

    def _offline(self, method: str) -> dict:
        raise Error(DomainErrorCode.NETWORK_DISABLED,
                    f"Сеть выключена — операция {method!r} недоступна офлайн")

    def health(self) -> dict:
        return {"status": "offline", "available": False,
                "reason": "Сеть выключена настройкой пользователя"}

    def version(self) -> dict:
        self._offline("version")

    def connection_state(self) -> dict:
        return {"available": False, "status": "offline", "hub_version": "",
                "reason": "Сеть выключена настройкой пользователя"}

    def register(self, username: str, password: str,
                 idempotency_key: str = "") -> dict:
        self._offline("register")

    def login(self, username: str, password: str) -> dict:
        self._offline("login")

    def search_tasks(self, q: str = "", module: str = "", language: str = "",
                     risk_class: str = "", page: int = 1,
                     page_size: int = 20) -> dict:
        self._offline("search_tasks")

    def get_task(self, task_id: str) -> dict:
        self._offline("get_task")

    def publish_task(self, task: dict, idempotency_key: str) -> dict:
        self._offline("publish_task")

    def task_history(self, task_id: str, page: int = 1,
                     page_size: int = 50) -> dict:
        self._offline("task_history")

    def submit_contribution(self, contribution: dict, idempotency_key: str) -> dict:
        self._offline("submit_contribution")

    def get_contribution(self, contribution_id: str) -> dict:
        self._offline("get_contribution")

    def list_contributions(self, task_id: str = "", state: str = "",
                           mine: bool = False, page: int = 1,
                           page_size: int = 20) -> dict:
        self._offline("list_contributions")

    def contribution_history(self, contribution_id: str, page: int = 1,
                              page_size: int = 50) -> dict:
        self._offline("contribution_history")

    def submit_review(self, review: dict, idempotency_key: str) -> dict:
        self._offline("submit_review")

    def list_reviews(self, contribution_id: str) -> dict:
        self._offline("list_reviews")

    def list_discussions(self, task_id: Optional[str] = None,
                         contribution_id: Optional[str] = None,
                         page: int = 1, page_size: int = 20) -> dict:
        self._offline("list_discussions")

    def post_discussion(self, body: dict, idempotency_key: str) -> dict:
        self._offline("post_discussion")

    def submit_report(self, report: dict, idempotency_key: str) -> dict:
        self._offline("submit_report")

    def list_reports(self, status: str = "open", page: int = 1,
                     page_size: int = 20) -> dict:
        self._offline("list_reports")

    def get_report(self, report_id: str) -> dict:
        self._offline("get_report")

    def resolve_report(self, report_id: str, resolution: str,
                       action: str = "") -> dict:
        self._offline("resolve_report")

    def search_skills(self, q: str = "", tag: str = "", state: str = "active",
                      latest_only: bool = True, page: int = 1,
                      page_size: int = 20) -> dict:
        self._offline("search_skills")

    def list_skills(self) -> dict:
        self._offline("list_skills")

    def get_skill(self, skill_id: str) -> dict:
        self._offline("get_skill")

    def skill_versions(self, skill_id: str) -> dict:
        self._offline("skill_versions")

    def download_skill_package(self, skill_id: str) -> bytes:
        self._offline("download_skill_package")

    def publish_skill(self, skill: dict, idempotency_key: str) -> dict:
        self._offline("publish_skill")

    def publish_skill_version(self, skill_id: str, skill: dict,
                               idempotency_key: str) -> dict:
        self._offline("publish_skill_version")

    def revoke_skill(self, skill_id: str, reason: str) -> dict:
        self._offline("revoke_skill")

    def list_notifications(self, unread_only: bool = False, page: int = 1,
                           page_size: int = 20) -> dict:
        self._offline("list_notifications")

    def mark_notifications_read(self, notification_ids: Optional[list] = None,
                                read_all: bool = False) -> dict:
        self._offline("mark_notifications_read")

    def export_my_data(self) -> dict:
        self._offline("export_my_data")

    def pull_feed(self, since: str, page: int = 1, page_size: int = 50) -> dict:
        self._offline("pull_feed")
