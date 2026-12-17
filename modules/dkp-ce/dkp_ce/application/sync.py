# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Синхронизация с Community Hub (ТЗ §7; сценарий приёмки 5).

Правила офлайн-outbox:
* офлайн-черновик сохраняется локально; отправка — только после ЯВНОГО
  подтверждения пользователя (не «молча при появлении сети»);
* перед отправкой пользователь видит точный payload (предпросмотр);
* идемпотентность: ключ отправки; повтор без дублей;
* конфликт версий (HTTP 409) — ручное разрешение пользователем;
* отзыв согласия прекращает синхронизацию.
"""
from __future__ import annotations

from typing import Optional

from dkp_ce.domain import (ConsentScope, Error, DomainErrorCode, new_id,
                           to_iso, utc_now)
from dkp_ce.domain.events import DomainEvent

OPERATION_TARGETS = {
    "publish_task": "task",
    "submit_contribution": "contribution",
    "submit_review": "review",
    "post_discussion": "discussion",
    "submit_report": "report",
    "publish_skill": "skill",
}

# Ключи, по которым из ПЛОСКОГО payload извлекается идентификатор
# сущности (v0.2.0: плоский контракт; обёрнутые payload v0.1.0 тоже
# поддерживаются — сначала проверяется обёртка).
_ENTITY_KEYS = {
    "task": ("task_id", "id"),
    "contribution": ("contribution_id", "id"),
    "review": ("contribution_id", "id"),
    "discussion": ("post_id", "parent_id", "task_id", "contribution_id", "id"),
    "report": ("target_id", "id"),
    "skill": ("skill_id", "name", "source_contribution_id"),
}


class SyncService:
    """Офлайн-очередь + явная отправка в Hub."""

    def __init__(self, ctx):
        self._ctx = ctx

    # -- постановка в очередь ------------------------------------------------------

    def enqueue(self, operation: str, payload: dict) -> dict:
        """Поставить элемент в офлайн-очередь (статус pending; НЕ отправлять).

        Payload — плоский доменный объект (задача/вклад/ревью/пост/жалоба/
        навык); обёрнутые формы v0.1.0 (``{"task": ...}`` и т.п.) принимаются.

        Ключ идемпотентности — SHA-256 от operation+сущность+версия:
        повторная постановка того же объекта не создаёт дублей.
        """
        if operation not in OPERATION_TARGETS:
            raise Error(DomainErrorCode.INVALID_SCHEMA, f"Неизвестная операция: {operation}")
        wrapped_key = OPERATION_TARGETS[operation]
        inner = payload.get(wrapped_key) if isinstance(
            payload.get(wrapped_key), dict) else None
        source = inner or payload
        entity_id = ""
        for key in _ENTITY_KEYS[wrapped_key]:
            if source.get(key):
                entity_id = str(source[key])
                break
        if not entity_id:
            raise Error(DomainErrorCode.INVALID_SCHEMA, "payload без идентификатора сущности")
        from dkp_ce.domain import sha256_hex, canonical_json
        idem = sha256_hex(canonical_json({
            "op": operation, "entity": entity_id,
            "version": source.get("version", payload.get("version", 0))})
            .encode("utf-8"))
        try:
            item_id = new_id()
            self._ctx.storage.outbox.put(item_id, operation, payload, idem,
                                         to_iso(utc_now()))
        except Exception as exc:
            # дубликат idempotency_key — вернуть существующий элемент
            for item in self._ctx.storage.outbox.list():
                if item["idempotency_key"] == idem:
                    return item
            raise
        self._ctx.events.publish(DomainEvent("hub.outbox_updated", {
            "item_id": item_id, "operation": operation}))
        return self._ctx.storage.outbox.get(item_id)

    def preview(self, item_id: str) -> dict:
        """Точный предпросмотр payload перед отправкой (ТЗ §7: preview exact payload)."""
        item = self._ctx.storage.outbox.get(item_id)
        if item is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Элемент очереди не найден: {item_id}")
        return {
            "item_id": item_id,
            "operation": item["operation"],
            "idempotency_key": item["idempotency_key"],
            "payload": item["payload"],
            "will_send_to": self._hub_target(),
            "note": "Отправка выполняется только после вашего явного подтверждения",
        }

    def _hub_target(self) -> str:
        base = self._ctx.storage.settings.get("hub_url", "")
        return base or "(Hub URL не задан)"

    # -- подтверждение и отправка ------------------------------------------------------

    def confirm_item(self, item_id: str) -> dict:
        """Пользователь подтвердил отправку ЭТОГО элемента (отдельное действие)."""
        item = self._ctx.storage.outbox.get(item_id)
        if item is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Элемент очереди не найден: {item_id}")
        if item["state"] != "pending":
            raise Error(DomainErrorCode.INVALID_STATE,
                        f"Элемент уже в состоянии {item['state']}")
        self._ctx.storage.outbox.update(item_id, state="confirmed",
                                        preview_acknowledged=True)
        self._ctx.events.publish(DomainEvent("hub.sync_confirmed", {"item_id": item_id}))
        return self._ctx.storage.outbox.get(item_id)

    def send_confirmed(self, item_id: str) -> dict:
        """Отправить подтверждённый элемент. Идемпотентно (Idempotency-Key).

        Возвращает результат: done | conflict | failed. Конфликт версий
        требует ручного разрешения (resolve_conflict).
        """
        item = self._ctx.storage.outbox.get(item_id)
        if item is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Элемент очереди не найден: {item_id}")
        if item["state"] not in ("confirmed", "failed"):
            raise Error(DomainErrorCode.INVALID_STATE,
                        f"Отправка требует предварительного подтверждения (state={item['state']})")
        if not self._ctx.network_enabled:
            raise Error(DomainErrorCode.NETWORK_DISABLED,
                        "Сеть выключена: включите сеть в настройках и повторите")
        self._ctx.policy.authorize(self._ctx.actor(), "hub.outbox_send", "hub:*")
        self._ctx.storage.outbox.update(item_id, attempts=item["attempts"] + 1)
        try:
            client = self._ctx.hub
            op = item["operation"]
            if op == "publish_task":
                client.publish_task(item["payload"], item["idempotency_key"])
            elif op == "submit_contribution":
                client.submit_contribution(item["payload"], item["idempotency_key"])
            elif op == "submit_review":
                client.submit_review(item["payload"], item["idempotency_key"])
            elif op == "post_discussion":
                client.post_discussion(item["payload"], item["idempotency_key"])
            elif op == "submit_report":
                client.submit_report(item["payload"], item["idempotency_key"])
            elif op == "publish_skill":
                client.publish_skill(item["payload"], item["idempotency_key"])
            else:
                raise Error(DomainErrorCode.INVALID_SCHEMA, f"Неизвестная операция: {op}")
            self._ctx.storage.outbox.update(item_id, state="done", last_error="")
            return self._ctx.storage.outbox.get(item_id)
        except Error as exc:
            if exc.code == DomainErrorCode.HUB_CONFLICT:
                self._ctx.storage.outbox.update(item_id, state="conflict",
                                                last_error=exc.message)
                self._ctx.events.publish(DomainEvent("hub.conflict", {"item_id": item_id}))
            else:
                self._ctx.storage.outbox.update(item_id, state="failed",
                                                last_error=exc.message)
            return self._ctx.storage.outbox.get(item_id)

    def send_all_confirmed(self) -> list[dict]:
        """Отправить все подтверждённые элементы (каждый был подтверждён явно)."""
        results = []
        for item in self._ctx.storage.outbox.list(state="confirmed"):
            results.append(self.send_confirmed(item["item_id"]))
        return results

    def resolve_conflict(self, item_id: str, resolution: str) -> dict:
        """Ручное разрешение конфликта: keep_local | use_remote | skip."""
        if resolution not in ("keep_local", "use_remote", "skip"):
            raise Error(DomainErrorCode.INVALID_SCHEMA,
                        "resolution: keep_local | use_remote | skip")
        item = self._ctx.storage.outbox.get(item_id)
        if item is None or item["state"] != "conflict":
            raise Error(DomainErrorCode.INVALID_STATE, "Разрешение требует состояния conflict")
        if resolution == "keep_local":
            # повторная отправка с новой версией (пользователь подтвердит снова)
            self._ctx.storage.outbox.update(item_id, state="pending",
                                            preview_acknowledged=False, attempts=0)
        elif resolution == "use_remote":
            self._ctx.storage.outbox.update(item_id, state="done",
                                            last_error="conflict resolved: remote kept")
        else:
            self._ctx.storage.outbox.update(item_id, state="done",
                                            last_error="conflict resolved: skipped")
        return self._ctx.storage.outbox.get(item_id)

    # -- feed ------------------------------------------------------------------------

    def pull_feed(self) -> dict:
        """Синхронизировать каталог Hub (только чтение, по явному разрешению сети)."""
        if not self._ctx.network_enabled:
            raise Error(DomainErrorCode.NETWORK_DISABLED, "Сеть выключена")
        self._ctx.policy.authorize(self._ctx.actor(), "hub.read", "hub:*")
        since = self._ctx.storage.settings.get("last_feed_sync", "")
        feed = self._ctx.hub.pull_feed(since)
        self._ctx.storage.settings.set("last_feed_sync", feed.get("until", to_iso(utc_now())))
        return feed

    # -- каталог Hub (поиск/фильтрация, DEV-002 §1) ----------------------------------

    def search_tasks(self, q: str = "", module: str = "", language: str = "",
                     risk_class: str = "", page: int = 1,
                     page_size: int = 20) -> dict:
        """Поиск задач каталога Hub с явными фильтрами (без персонализации)."""
        if not self._ctx.network_enabled:
            raise Error(DomainErrorCode.NETWORK_DISABLED, "Сеть выключена")
        self._ctx.policy.authorize(self._ctx.actor(), "hub.read", "hub:*")
        return self._ctx.hub.search_tasks(q=q, module=module, language=language,
                                          risk_class=risk_class, page=page,
                                          page_size=page_size)

    def pull_catalog(self) -> dict:
        """Полный снимок каталога задач Hub (для локального кэша UI).

        Возвращает {tasks: [...], pulled_at}; кэш хранится в настройках
        профиля и доступен офлайн (последний успешный снимок).
        """
        if not self._ctx.network_enabled:
            raise Error(DomainErrorCode.NETWORK_DISABLED, "Сеть выключена")
        self._ctx.policy.authorize(self._ctx.actor(), "hub.read", "hub:*")
        result = self._ctx.hub.search_tasks(page_size=100)
        snapshot = {"tasks": result.get("tasks", []),
                    "total": result.get("total", 0),
                    "pulled_at": to_iso(utc_now())}
        self._ctx.storage.settings.set("hub_catalog_cache", snapshot)
        return snapshot

    def cached_catalog(self) -> dict:
        """Последний кэш каталога (без сети; честно пуст, если снимка нет)."""
        return self._ctx.storage.settings.get("hub_catalog_cache", {})

    # -- уведомления о состоянии вклада (DEV-002 §1) --------------------------------

    def pull_notifications(self, unread_only: bool = False) -> dict:
        """Личные уведомления Hub. unread_only — только непрочитанные."""
        if not self._ctx.network_enabled:
            raise Error(DomainErrorCode.NETWORK_DISABLED, "Сеть выключена")
        self._ctx.policy.authorize(self._ctx.actor(), "hub.read", "hub:*")
        return self._ctx.hub.list_notifications(unread_only=unread_only)

    def mark_notifications_read(self, notification_ids: Optional[list] = None,
                                read_all: bool = False) -> dict:
        if not self._ctx.network_enabled:
            raise Error(DomainErrorCode.NETWORK_DISABLED, "Сеть выключена")
        self._ctx.policy.authorize(self._ctx.actor(), "hub.read", "hub:*")
        return self._ctx.hub.mark_notifications_read(
            notification_ids=notification_ids, read_all=read_all)

    # -- состояние соединения (DEV-002 §2: восстановление соединения) ---------------

    def connection_state(self) -> dict:
        """Проверка доступности Hub для индикатора UI (без исключений)."""
        if not self._ctx.network_enabled:
            return {"available": False, "status": "offline",
                    "hub_version": "",
                    "reason": "Сеть выключена настройкой пользователя"}
        try:
            state = self._ctx.hub.connection_state()
        except Error as exc:
            return {"available": False, "status": "error", "hub_version": "",
                    "reason": exc.message}
        return state

    def pending(self) -> list[dict]:
        """Очередь для UI: pending/confirmed/failed/conflict с текстом статуса."""
        items = self._ctx.storage.outbox.list()
        return [i for i in items if i["state"] != "done"]
