# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Общие настройки тестов DKP Graphics Studio в DKP OS: пакет ``dkpgraphics`` — из корня рабочей копии
модуля, Qt — offscreen. Все данные — синтетические, во временных каталогах теста."""
from __future__ import annotations

import os
import sys
from pathlib import Path

MODULE_ROOT = Path(__file__).resolve().parent.parent
if str(MODULE_ROOT) not in sys.path:
    sys.path.insert(0, str(MODULE_ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
