# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Портфолио и авторство (ТЗ §3 «Портфолио»; CE-7).

* карточка фактического результата с ролями (идея/код/тест/доки/reviewer) и
  AI provenance;
* экспорт PNG и текст; копирование ссылки — только по инициативе
  пользователя; БЕЗ referral-трекинга в URL;
* скрытие имени (псевдоним опционален; отсутствие имени не снижает прав);
* отклонённый вклад не маркируется как выпущенный.
"""
from __future__ import annotations

from typing import Optional

from dkp_ce.domain import (Contribution, Error, DomainErrorCode, Role, new_id,
                          to_iso, utc_now)
from dkp_ce.domain.events import DomainEvent
from dkp_ce.domain.lifecycle import MERGED, RELEASED


class PortfolioService:
    """Карточки результатов и авторство."""

    def __init__(self, ctx):
        self._ctx = ctx

    def _get(self, contribution_id: str) -> Contribution:
        contrib = self._ctx.storage.contributions.get_contribution(contribution_id)
        if contrib is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Вклад не найден: {contribution_id}")
        return contrib

    def card(self, contribution_id: str, include_alias: bool = True) -> dict:
        """Публичная карточка вклада: фактический результат и авторство.

        Карточка содержит только факты: состояние, роли, provenance ИИ,
        ссылку на PR/релиз (если есть внешнее доказательство). Псевдоним —
        по явному желанию; трекинговых параметров в ссылках нет.
        """
        self._ctx.policy.authorize(self._ctx.actor(), "portfolio.read",
                                    f"contribution:{contribution_id}")
        contrib = self._get(contribution_id)
        task = self._ctx.storage.tasks.get_task(contrib.task_id)
        card = {
            "card_id": new_id(),
            "contribution_id": contrib.contribution_id,
            "title": task.title if task else contrib.task_id,
            "module": task.module if task else "",
            "state": contrib.state,
            "released": contrib.state == RELEASED,
            "roles": [r.value for r in contrib.roles],
            "ai_provenance": [p.to_dict() for p in contrib.model_provenance],
            "verified_criteria": sum(1 for e in contrib.test_evidence if e.passing),
            "total_mandatory": len(task.mandatory_criteria) if task else 0,
            "reviews": len(contrib.review_refs),
            "exported_at": to_iso(utc_now()),
        }
        external = contrib.artifact.get("external_evidence")
        if external:
            card["external_ref"] = external.get("ref", "")
        if include_alias and contrib.author_alias:
            card["author_alias"] = contrib.author_alias
        return card

    def export_text(self, contribution_id: str, include_alias: bool = True) -> str:
        """Текстовая карточка (маркдаун) для копирования/сохранения пользователем."""
        card = self.card(contribution_id, include_alias=include_alias)
        lines = [
            f"# {card['title']}",
            f"Модуль: {card['module']}",
            f"Статус: {card['state']}" + (" (выпущено)" if card["released"] else ""),
            f"Проверено критериев: {card['verified_criteria']}/{card['total_mandatory']}",
            f"Ревью: {card['reviews']}",
        ]
        if "author_alias" in card:
            lines.append(f"Автор (псевдоним): {card['author_alias']}")
        if card["roles"]:
            roles_ru = {"idea_author": "автор идеи", "code_author": "автор кода",
                        "test_author": "автор тестов", "doc_author": "автор документации",
                        "reviewer": "ревьюер", "ai_assisted": "с участием ИИ"}
            lines.append("Роли: " + ", ".join(roles_ru.get(r, r) for r in card["roles"]))
        if card["ai_provenance"]:
            lines.append("Provenance ИИ: " + "; ".join(
                f"{p['provider']}/{p['model']}" for p in card["ai_provenance"]))
        if card.get("external_ref"):
            lines.append(f"Внешняя ссылка: {card['external_ref']}")
        return "\n".join(lines)

    def export_png(self, contribution_id: str, out_path: str,
                   include_alias: bool = True, width: int = 640) -> str:
        """Экспорт карточки в PNG. Проверяет полномочия и возвращает карточку;
        сам рендер выполняет UI-слой (``ui/widgets/card_renderer.py``), т.к.
        application-слой не импортирует Qt (ТЗ §2). Метод оставлен для
        документированного использования UI-адаптерами и тестами: он делегирует
        рендер через ``dkp_ce.ui.widgets.card_renderer``.
        """
        import importlib
        try:
            renderer = importlib.import_module("dkp_ce.ui.widgets.card_renderer")
        except ImportError as exc:  # pragma: no cover — Qt отсутствует
            raise Error(DomainErrorCode.INTERNAL,
                        "Рендер PNG недоступен без PySide6 "
                        "(ui.widgets.card_renderer)") from exc
        self._ctx.policy.authorize(self._ctx.actor(), "portfolio.export",
                                    f"contribution:{contribution_id}")
        card = self.card(contribution_id, include_alias=include_alias)
        return renderer.render_card_png(card, out_path, width=width)

    def share_link(self, contribution_id: str) -> str:
        """Ссылка на карточку (копируется ТОЛЬКО по действию пользователя).

        Никаких referral-параметров и трекинга: чистый URL вклада на Hub
        (если сеть включена) или локальный идентификатор.
        """
        self._ctx.policy.authorize(self._ctx.actor(), "portfolio.export",
                                    f"contribution:{contribution_id}")
        if self._ctx.network_enabled:
            base = self._ctx.storage.settings.get("hub_url", "")
            if base:
                return f"{base.rstrip('/')}/contributions/{contribution_id}"
        return f"dkp-ce://contribution/{contribution_id}"
