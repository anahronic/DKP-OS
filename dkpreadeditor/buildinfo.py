# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Что именно запущено (S-28 §1): версия, коммит рабочей копии и канал установки — для «О программе».

Канал: Stable (``.stable``, обычный профиль пользователя), Development (рабочая копия с профилем
``.dkp-profile/dev``), Testing (автотесты, временный профиль). Его передаёт ``tools/contours.py``
переменной ``DKP_CHANNEL``; без неё канал определяется по папке программы и профилю. Секреты и пути
к данным пользователя не показываются.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .profile import profile_dir
from .utils import APP_VERSION

APP_ROOT = Path(__file__).resolve().parents[1]
CHANNELS = ("Stable", "Development", "Testing")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def channel() -> str:
    env = os.environ.get("DKP_CHANNEL", "").strip()
    if env in CHANNELS:
        return env
    if ".stable" in APP_ROOT.parts:
        return "Stable"
    prof = profile_dir()
    if prof is None:
        return "Stable"                      # обычный профиль пользователя
    return "Development" if prof.parent.name == ".dkp-profile" else "Testing"


def _git(*args):
    try:
        r = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=str(APP_ROOT), capture_output=True,
                           text=True, timeout=10, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def build_info() -> dict:
    """Версия, коммит (``None`` — не рабочая копия Git), признак незафиксированных изменений, канал."""
    commit = _git("rev-parse", "HEAD") if (APP_ROOT / ".git").exists() else None
    dirty = bool(_git("status", "--porcelain", "--untracked-files=no")) if commit else False
    return {"version": APP_VERSION, "commit": commit, "dirty": dirty, "channel": channel(),
            "isolated_profile": profile_dir() is not None}


def describe(info=None) -> str:
    info = info or build_info()
    commit = (info["commit"][:12] + (" +" if info["dirty"] else "")) if info["commit"] else "—"
    return f"{info['version']} · {info['channel']} · {commit}"
