# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Профиль данных: где хранятся настройки и данные приложения.

По умолчанию (как в версии 1.4): настройки — QSettings("DKPReadEditor", "DKPReadEditor")
(на Windows — реестр), данные — %APPDATA%\\DKPReadEditor.

Если задана переменная окружения DKP_PROFILE_DIR, используется изолированный профиль:
настройки — <DKP_PROFILE_DIR>/settings.ini, данные — <DKP_PROFILE_DIR>/data.
Так работают автотесты (контур Testing) и разрабатываемая версия (контур Development),
не затрагивая настройки и данные стабильной версии (контур Stable). См. docs/architecture/adr/0005.

Модуль не импортирует ничего из пакета, чтобы его можно было использовать из i18n и utils.
"""
import os
from pathlib import Path

from PySide6.QtCore import QSettings

ENV_VAR = "DKP_PROFILE_DIR"
ORG = APP = "DKPReadEditor"


def profile_dir():
    """Каталог изолированного профиля или None, если используется профиль по умолчанию."""
    p = os.environ.get(ENV_VAR, "").strip()
    return Path(p).resolve() if p else None


def is_isolated() -> bool:
    return profile_dir() is not None


def qsettings() -> QSettings:
    d = profile_dir()
    if d is not None:
        d.mkdir(parents=True, exist_ok=True)
        return QSettings(str(d / "settings.ini"), QSettings.IniFormat)
    return QSettings(ORG, APP)
