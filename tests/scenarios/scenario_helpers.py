# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Помощники сквозных сценариев S-25 §10 (обвязка — ``conftest.py``)."""
import time
from pathlib import Path

MODULES = Path(__file__).resolve().parents[2] / "modules"
CORPUS = [
    "Система DKP хранит долговременную память в sqlite. Память переживает перезапуск.",
    "Сон консолидирует знания. Сон удаляет дубликаты. Сон запускается вручную.",
    "Навык проверяется тестом. Навык хранит процедуру. Навык отзывается модератором.",
    "Политика запрещает по умолчанию. Разрешение выдаётся грантом со сроком.",
] * 4
ACE_TASK_PERMS = ["command.read", "command.exec", "inference.generate", "models.register", "jobs.submit",
                  "jobs.cancel", "jobs.stop_all", "settings.read"]


def require_isolated(dkp):
    """Сценарии с недоверенным исполнением — только в изолированной среде (S-26). Где она обязательна
    (``DKP_REQUIRE_SANDBOX`` в CI), её отсутствие — ошибка, иначе — пропуск с пометкой платформы."""
    import os

    import pytest

    from dkpreadeditor.core import sandbox as S
    if dkp.sandbox.levels().get(S.ISOLATED):
        return
    reasons = "; ".join(f"{c.backend}: {c.reason}" for c in dkp.sandbox.capabilities() if c.level == S.ISOLATED)
    if S.ISOLATED in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
        pytest.fail(f"уровень isolated обязателен в этом окружении, но недоступен: {reasons}")
    pytest.skip(f"PLATFORM: на этом компьютере нет изолированной среды DKP OS: {reasons}")


def user_repo(tmp_path: Path, files: dict) -> dict:
    """Локальный git-репозиторий пользователя с одним коммитом (без глобальных настроек git)."""
    import os
    import subprocess
    repo = tmp_path / "user-repo"
    repo.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def git(*args):
        return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True)
    git("init", "-q", "-b", "main")
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    return {"path": str(repo), "base": git("rev-parse", "HEAD").stdout.strip(), "git": git}


def enable_ce(dkp):
    """DKP-CE со всеми правами манифеста, кроме сетевых Hub и GitHub."""
    import json
    manifest = json.loads((MODULES / "dkp-ce" / "dkp-plugin.json").read_text(encoding="utf-8"))
    perms = [p for p in manifest["permissions"] if not p.startswith(("hub.", "github."))]
    dkp.mm.enable("dkp-ce", perms)
    assert dkp.mm.activate("dkp-ce")["state"] == "active"
    return dkp.mm._handles["dkp-ce"][1].services


def ace_of(mm):
    handle = mm._handles["dkp-ace"][1]
    return getattr(handle, "_services", handle)


def enable_ace(dkp, perms=ACE_TASK_PERMS, train=True):
    dkp.mm.enable("dkp-ace", perms)
    assert dkp.mm.activate("dkp-ace")["state"] == "active"
    ace = ace_of(dkp.mm)
    if train:
        ace.models.register_corpus(CORPUS)
    return ace


def wait_until(predicate, timeout=30.0, step=0.02):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def slow_engine(ace, started=None):
    """Движок, который генерирует до отмены (по куску каждые 10 мс): длительная ИИ-работа для сценариев E и F.
    Отмена — тем же токеном, что у задачи планировщика."""
    from dkp_ace.ports import GenerationChunk

    def generate(request, token=None, on_chunk=None):
        if started is not None:
            started.append(request.prompt)
        words = []
        for _ in range(6000):
            if token is not None and token.cancelled:
                return GenerationChunk(text=" ".join(words), tokens=len(words), finished=True,
                                       finish_reason="cancelled")
            words.append("w")
            if on_chunk:
                on_chunk(GenerationChunk(text="w ", tokens=1))
            time.sleep(0.01)
        return GenerationChunk(text=" ".join(words), tokens=len(words), finished=True, finish_reason="length")
    ace.models.generate = generate
    return generate
