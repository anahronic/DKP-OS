# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Standalone-запуск DKP-CE: ``python -m dkp_ce``.

Создаёт QApplication (embedded-режим его НЕ создаёт — это делает хост) и
открывает CEWindow. Engine (сервисы, политика, хранилище) — тот же, что и
при встраивании в DKP-OS (ТЗ §2, §10).
"""
from __future__ import annotations

import os
import sys


def main() -> int:
    from PySide6.QtWidgets import QApplication
    from dkp_ce.application import Services, build_context
    from dkp_ce.i18n import set_language
    from dkp_ce.ui.main_window import CEWindow
    from dkp_ce.ui.theme import apply_theme

    app = QApplication(sys.argv[:1])
    app.setApplicationName("DKP-CE")
    ctx = build_context()
    services = Services(ctx)
    set_language(ctx.language)
    window = CEWindow(services)
    apply_theme(app, ctx.theme)
    window.resize(1100, 700)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
