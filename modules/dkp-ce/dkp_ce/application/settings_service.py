# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Настройки и данные пользователя (ТЗ §3 «Настройки»; сценарии приёмки 8).

* язык RU/EN/HE, тема light/dark (по умолчанию — тема хоста);
* сеть/участие в community — выключены по умолчанию;
* экспорт всех данных (bundle) и удаление локальных данных;
* объяснение необратимости публичных Git-копий перед удалением;
* журнал аудита локально;
* отзыв согласий прекращает синхронизацию.
"""
from __future__ import annotations

import json
import os
from typing import Optional

from dkp_ce.domain import (Consent, ConsentScope, Error, DomainErrorCode, new_id,
                           to_iso, utc_now)
from dkp_ce.domain.events import DomainEvent

LANGUAGES = ("ru", "en", "he")
THEMES = ("light", "dark")


class SettingsService:
    """Настройки профиля CE (изоляция от настроек хост-ОС, ТЗ §10)."""

    def __init__(self, ctx):
        self._ctx = ctx

    # -- язык и тема ------------------------------------------------------------

    def set_language(self, language: str) -> None:
        if language not in LANGUAGES:
            raise Error(DomainErrorCode.INVALID_SCHEMA,
                        f"Язык: {'/'.join(LANGUAGES)}")
        self._ctx.storage.settings.set("language", language)
        self._ctx.events.publish(DomainEvent("settings.changed", {"key": "language"}))

    def set_theme(self, theme: str) -> None:
        if theme not in THEMES:
            raise Error(DomainErrorCode.INVALID_SCHEMA,
                        f"Тема: {'/'.join(THEMES)}")
        self._ctx.storage.settings.set("theme", theme)
        self._ctx.events.publish(DomainEvent("settings.changed", {"key": "theme"}))

    # -- сеть и community (по умолчанию выключены) ---------------------------------

    def set_network_enabled(self, enabled: bool, hub_url: str = "",
                            hub_token: str = "") -> None:
        """Явное включение/выключение сети. URL хаба задаётся отдельно, не хардкодится.

        При включении без явного ``hub_token`` используется ранее сохранённый
        токен входа (вход через экран Hub сохраняет его в профиле)."""
        self._ctx.storage.settings.set("network_enabled", bool(enabled))
        if enabled:
            if not hub_url.startswith(("http://", "https://")):
                raise Error(DomainErrorCode.INVALID_SCHEMA,
                            "URL Hub должен начинаться с http:// или https://")
            self._ctx.storage.settings.set("hub_url", hub_url)
            if not hub_token:
                # повторное включение сети сохраняет последний токен входа
                hub_token = str(self._ctx.storage.settings.get("hub_token", "")
                                or "")
            if hub_token:
                # токен — в локальном профиле (не в логах; см. SECURITY_MODEL)
                self._ctx.storage.settings.set("hub_token", hub_token)
            from dkp_ce.adapters.hub_http import HubHTTPClient
            self._ctx.hub = HubHTTPClient(hub_url, token=hub_token)
        else:
            from dkp_ce.adapters.hub_http import NullHubClient
            self._ctx.hub = NullHubClient()
        self._ctx.events.publish(DomainEvent("settings.changed", {"key": "network_enabled"}))

    def set_community_enabled(self, enabled: bool) -> None:
        """Участие в community выключено по умолчанию; отключение без потерь функций ОС."""
        self._ctx.storage.settings.set("community_enabled", bool(enabled))
        self._ctx.events.publish(DomainEvent("settings.changed", {"key": "community_enabled"}))

    # -- согласия --------------------------------------------------------------------

    def grant_consent(self, scope: str, months: int = 6) -> Consent:
        """Выдать явное согласие (publish/ai/skill_export/hub_sync)."""
        if scope not in (s.value for s in ConsentScope):
            raise Error(DomainErrorCode.INVALID_SCHEMA, f"Неизвестная область: {scope}")
        consent = Consent(consent_id=new_id(), subject=self._ctx.local_subject,
                          scope=ConsentScope(scope),
                          expires_at=Consent.default_expiry(months))
        self._ctx.storage.consents.save_consent(consent)
        self._ctx.events.publish(DomainEvent("consent.granted", {
            "consent_id": consent.consent_id, "scope": scope}))
        return consent

    def revoke_consent(self, consent_id: str) -> Consent:
        """Отозвать согласие. Hub_sync останавливает синхронизацию."""
        consent = self._ctx.storage.consents.get_consent(consent_id)
        if consent is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Согласие не найдено: {consent_id}")
        consent.revoke()
        self._ctx.storage.consents.save_consent(consent)
        self._ctx.events.publish(DomainEvent("consent.revoked", {
            "consent_id": consent_id, "scope": consent.scope.value}))
        return consent

    # -- данные ----------------------------------------------------------------------

    def export_data(self, out_path: str) -> str:
        """Экспорт bundle всех локальных данных (схема dkp-ce-export/v1)."""
        self._ctx.policy.authorize(self._ctx.actor(), "data.export", "data:*")
        data = self._ctx.storage.export_all()
        os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        self._ctx.events.publish(DomainEvent("data.exported", {"path": out_path}))
        return out_path

    def import_data(self, in_path: str, on_conflict: str = "skip") -> dict:
        with open(in_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return self._ctx.storage.import_all(data, on_conflict=on_conflict)

    def delete_all_data(self, acknowledged_public_copies: bool = False) -> dict:
        """Удаление локальных данных.

        Перед удалением пользователь подтверждает понимание: уже
        опубликованные Git-копии необратимы и не могут быть стёрты локально
        (объяснение показывается в UI; без подтверждения удаление запрещено).
        """
        self._ctx.policy.authorize(self._ctx.actor(), "data.delete", "data:*")
        if not acknowledged_public_copies:
            raise Error(DomainErrorCode.INVALID_STATE,
                        "Подтвердите понимание: публичные Git-копии уже опубликованного "
                        "необратимы; локальное удаление их не стирает")
        counts = {
            "tasks": len(self._ctx.storage.tasks.list_tasks()),
            "contributions": len(self._ctx.storage.contributions.list_contributions()),
            "skills": len(self._ctx.storage.skills.list_skills()),
        }
        self._ctx.storage.wipe()
        self._ctx.events.publish(DomainEvent("data.deleted", {"counts": counts}))
        return counts

    # -- журнал ------------------------------------------------------------------------

    def audit_tail(self, limit: int = 100) -> list[dict]:
        """Локальный журнал аудита (только свои операции, минимум метаданных)."""
        self._ctx.policy.authorize(self._ctx.actor(), "audit.read_local", "audit:*")
        events = self._ctx.storage.audit.tail(limit)
        return [e.to_dict() for e in reversed(events)]
