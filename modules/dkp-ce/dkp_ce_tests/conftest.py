# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Общие фикстуры тестов DKP-CE.

Все тесты работают только с синтетическими данными во временных каталогах
(AGENTS.md §6). Профиль CE изолируется через DKP_CE_PROFILE_DIR.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))   # DKP OS: пакет dkp_ce — в корне рабочей копии модуля
sys.path.insert(0, str(PROJECT_ROOT / "server"))

# Qt offscreen для headless-окружения CI
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture()
def profile(tmp_path, monkeypatch):
    """Изолированный профиль CE во временном каталоге."""
    profile_dir = tmp_path / "profile"
    profile_dir.mkdir()
    monkeypatch.setenv("DKP_CE_PROFILE_DIR", str(profile_dir))
    return profile_dir


@pytest.fixture()
def services(profile):
    from dkp_ce.application import Services, build_context
    ctx = build_context()
    svc = Services(ctx)
    yield svc
    svc.shutdown()


@pytest.fixture()
def synth_repo(tmp_path):
    """Синтетический git-репозиторий с одним файлом и двумя коммитами.

    Никаких данных пользователя — только сгенерированный тестовый контент
    (AGENTS.md §6).
    """
    repo = tmp_path / "synthrepo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    def git(*args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or repo, env=env,
                              capture_output=True, text=True, check=True)
    git("init", "-q", "-b", "main")
    (repo / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    base_sha = git("rev-parse", "HEAD").stdout.strip()
    # второй коммит не нужен для базы; задача пинится на base
    return {"path": str(repo), "base": base_sha, "git": git,
            "app_py": str(repo / "app.py")}


@pytest.fixture()
def hub_app(tmp_path):
    """Hub-приложение на in-memory SQLite + TestClient."""
    from fastapi.testclient import TestClient
    from dkp_ce_hub.app import create_app
    app = create_app(db_url="sqlite:///:memory:")
    client = TestClient(app)
    return app, client
