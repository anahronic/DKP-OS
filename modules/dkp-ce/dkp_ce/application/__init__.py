# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Application-слой DKP-CE: сервисы поверх домена (ТЗ §2).

UI работает ТОЛЬКО через эти сервисы и типизированные события. Сервисы
проверяют полномочия через Policy Gate на каждом привилегированном пути
(не только в UI). Домен не импортирует этот слой.
"""
from .context import (AppContext, APP_NAME, APP_VERSION, build_context,
                      default_profile_dir, shutdown_context)
from .ideas import CatalogService, IdeaDraft, IdeaService
from .workspace import WorkspaceService
from .review_service import ReviewService
from .portfolio import PortfolioService
from .skills import AdaptiveHelpService, SkillsService
from .settings_service import SettingsService
from .sync import SyncService


class Services:
    """Фасад всех сервисов приложения (собирается из AppContext)."""

    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self.catalog = CatalogService(ctx)
        self.ideas = IdeaService(ctx)
        self.workspace = WorkspaceService(ctx)
        self.review = ReviewService(ctx)
        self.portfolio = PortfolioService(ctx)
        self.skills = SkillsService(ctx)
        self.help = AdaptiveHelpService(ctx)
        self.settings = SettingsService(ctx)
        self.sync = SyncService(ctx)

    def shutdown(self) -> None:
        shutdown_context(self.ctx)


__all__ = ["AppContext", "APP_NAME", "APP_VERSION", "build_context",
           "default_profile_dir", "shutdown_context", "CatalogService", "IdeaDraft",
           "IdeaService", "WorkspaceService", "ReviewService", "PortfolioService",
           "SkillsService", "AdaptiveHelpService", "SettingsService", "SyncService",
           "Services"]
