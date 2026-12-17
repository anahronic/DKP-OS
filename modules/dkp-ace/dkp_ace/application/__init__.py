# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Application-слой DKP-ACE: единые use cases для GUI, CLI и API.

GUI и CLI работают ТОЛЬКО через эти сервисы (ACE-R02). Сервисы
проверяют полномочия через PolicyGate на каждом привилегированном
пути. Ядро (domain/policy/storage/adapters) не импортирует Qt.
"""
from .context import (AppContext, APP_NAME, APP_VERSION, Services,
                      build_context, build_services, default_profile_dir,
                      shutdown_context)

__all__ = ["AppContext", "APP_NAME", "APP_VERSION", "Services",
           "build_context", "build_services", "default_profile_dir",
           "shutdown_context"]
