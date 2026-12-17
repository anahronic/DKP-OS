# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Общие фикстуры тестов DKP-ACE.

Все тесты работают на синтетических данных во временных профилях
(ACE-R13: тесты на синтетических данных). Qt — offscreen для CI.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))   # DKP OS: пакет dkp_ace — в корне рабочей копии модуля
sys.path.insert(0, str(PROJECT_ROOT / "lab_candidates"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

CORPUS_TEXTS = [
    "Система DKP хранит долговременную память в sqlite. Память переживает перезапуск.",
    "Сон консолидирует знания. Сон удаляет дубликаты. Сон запускается вручную.",
    "Навык проверяется тестом. Навык хранит процедуру. Навык отзывается модератором.",
    "Менеджер ресурсов выбирает профиль. Профиль ограничивает потоки.",
    "Политика запрещает по умолчанию. Разрешение выдаётся грантом со сроком.",
] * 4


@pytest.fixture()
def profile(tmp_path, monkeypatch):
    profile_dir = tmp_path / "profile"
    profile_dir.mkdir()
    monkeypatch.setenv("DKP_ACE_PROFILE_DIR", str(profile_dir))
    return profile_dir


@pytest.fixture()
def services(profile):
    from dkp_ace.application import Services, build_context
    ctx = build_context()
    svc = Services(ctx)
    yield svc
    svc.shutdown()


@pytest.fixture()
def trained_services(services):
    """Сервисы с обученным n-грамм движком (реальная модель)."""
    services.models.register_corpus(CORPUS_TEXTS)
    return services
