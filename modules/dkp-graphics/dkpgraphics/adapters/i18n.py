# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Строки интерфейса Graphics Studio: в DKP OS — переводы оболочки (RU, EN, HE, справа налево), отдельно — как
есть (русский)."""
from __future__ import annotations


def tr(text: str) -> str:
    try:
        from dkpreadeditor.i18n import _t
    except ImportError:
        return text
    return _t(text)


def is_rtl() -> bool:
    try:
        from dkpreadeditor.i18n import is_rtl as host_rtl
    except ImportError:
        return False
    return bool(host_rtl())
