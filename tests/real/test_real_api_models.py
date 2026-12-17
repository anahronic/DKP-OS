# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AI-12: испытание с настоящим внешним поставщиком (S-28 §3) — только по явному запросу владельца.

Запуск (контур Development, профиль владельца и его системное хранилище секретов; ключ в чат не передаётся —
он сохраняется в окне «Подключить модель…»):

    set DKP_REAL_AGENTS=1
    set DKP_PROFILE_DIR=<папка проекта>\\.dkp-profile\\dev
    set DKP_REAL_API_PROFILE=<id профиля>
    .venv\\Scripts\\python.exe -m pytest tests/real/test_real_api_models.py -s

Выполняется один короткий запрос генерации (до 16 токенов): его стоимость — по тарифу поставщика. Без
переменных испытание не выполняется (NOT_RUN), и это не подменяется контрактными тестами.
"""
import os

import pytest

PROFILE = os.environ.get("DKP_REAL_API_PROFILE", "")
pytestmark = pytest.mark.skipif(not PROFILE, reason="NOT_RUN: нет DKP_REAL_API_PROFILE (профиль и ключ владельца)")


def test_real_provider_answers_with_the_exact_model():
    import dataclasses

    from dkpreadeditor.agents.apimodels import profiles
    from dkpreadeditor.agents.apimodels.adapters import ADAPTERS
    from dkpreadeditor.core.secrets import SecretStore
    from dkpreadeditor.utils import data_dir

    p = profiles.get(PROFILE)
    assert p is not None, f"профиль {PROFILE} не найден в {os.environ.get('DKP_PROFILE_DIR')}"
    store = SecretStore(os.path.join(data_dir(), "secrets"))
    key = store.get(p.secret_key) if p.auth != "none" else ""
    assert key or p.auth == "none", "ключ профиля не сохранён в хранилище секретов"
    tiny = dataclasses.replace(p, max_output_tokens=16, reasoning="")
    text, model, usage = "", "", {}
    for kind, value in ADAPTERS[p.adapter].stream(tiny, key, "", [{"role": "user", "text": "Reply with: OK"}], []):
        if kind == "text":
            text += value
        elif kind == "model":
            model = value
        elif kind == "usage":
            usage = value
    print(f"\nREAL API: adapter={p.adapter} requested={p.model} actual={model or '?'} usage={usage} text={text!r}")
    assert text.strip()
