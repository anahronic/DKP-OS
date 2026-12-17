# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.adapters.dkpos — интеграция студии в DKP-OS (DKPReadEditor).

Регистрация обработчика графических форматов в реестре команд студий
(dkpreadeditor.studios.register_builtin, ADR-0003): файлы графики
открываются в графическую студию вместо fallback-просмотрщика.
Интеграционный патч — в dkp-os branch graphics-studio (см.
INTEGRATION_DKPOS.md); модуль самодостаточен (архитектура §1.2).
"""
from __future__ import annotations

GRAPHICS_FORMATS = ("dkpg", "psd", "psb", "ora", "png", "jpeg", "jpg",
                    "tif", "tiff", "webp", "bmp", "gif", "svg", "ico",
                    "tga", "avif", "jxl", "heic", "heif")

HANDLER_NAME = "graphics.edit"
HANDLER_TITLE = "Графический редактор DKP"


def register_handler(handlers) -> None:
    """Регистрация в HandlerRegistry DKPReadEditor (вид: см. студии)."""
    from ..studio.app import GraphicsStudio

    def _open(host, path, data):
        win = host.graphics_window()
        if win is None:
            win = GraphicsStudio(host=host)
            host.set_graphics_window(win)
        win.show()
        win.open_document(path)
        return win

    handlers.register(type(handlers.get("pdf.view"))(
        HANDLER_NAME, HANDLER_TITLE, GRAPHICS_FORMATS, _open))


def studio_manifest() -> dict:
    """Манифест студии для оболочки DKP-OS."""
    return {
        "id": "graphics.edit",
        "title": HANDLER_TITLE,
        "formats": list(GRAPHICS_FORMATS),
        "workspaces": ["photo", "draw", "vector", "animate", "batch"],
        "self_sufficient": True,
        "integration": "dkpreadeditor.studios.register_builtin + "
                       "mainwindow.graphics (ветка graphics-studio)",
    }
