# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Задача разработки в отдельной рабочей копии — основа сценария самостоятельной разработки
DKP OS (2J, S-17 §4, S-11 §24).

Задача = отдельная рабочая копия Git (worktree, ``core/workspaces``) на новой ветке ``dev/<имя>``
от текущего коммита. Основная рабочая копия, ветки пользователя и файлы работающей DKP OS не
меняются: агент работает только в копии задачи; тесты, коммит и откат — тоже в ней.

Здесь — части без Qt: имя ветки, подсказка агенту, команда и разбор результатов тестов.
"""
from __future__ import annotations

import os
import re
import sys
import unicodedata
from dataclasses import asdict, dataclass, field
from pathlib import Path

_TRANSLIT = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "",
    "э": "e", "ю": "yu", "я": "ya"})
MAX_OUTPUT = 200_000
TAIL = 6000


def slug(title: str, limit: int = 40) -> str:
    """Латинское имя для ветки: «Добавить функцию» → ``dobavit-funkciyu``."""
    t = unicodedata.normalize("NFKD", (title or "").lower().translate(_TRANSLIT))
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9]+", "-", t).strip("-")
    return (t[:limit].rstrip("-")) or "task"


def branch_name(title: str, short_id: str) -> str:
    return f"dev/{slug(title)}-{short_id[:6]}"


@dataclass
class DevTask:
    ws_id: str
    title: str
    repo: str
    branch: str
    base_commit: str
    root: str
    created: str
    return_root: str = ""
    tests: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "DevTask | None":
        try:
            return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})
        except (TypeError, KeyError):
            return None


def agent_prompt(task: DevTask) -> str:
    """Начальное задание агенту: прочитать правила проекта и его состояние, затем выполнить задачу."""
    return (f"Задача разработки: {task.title}\n\n"
            f"Ты работаешь в отдельной рабочей копии на ветке {task.branch} (папка {task.root}). "
            "Основная рабочая копия и работающая DKP OS не должны меняться.\n"
            "1. Прочитай AGENTS.md (и CLAUDE.md, если есть) и PROJECT_STATE.json.\n"
            "2. Найди нужные исходные файлы и предложи изменение (кратко: что и зачем).\n"
            "3. Вноси изменения только в этой папке; каждое изменение пользователь подтверждает.\n"
            "4. Запусти тесты (инструмент DKP OS dev.run_tests или pytest) и покажи результаты.\n"
            "5. Обнови документацию, если изменение её касается.\n"
            "6. Подготовь сообщение коммита; коммит делает пользователь (или git.commit с его подтверждения).")


def find_python(repo: str) -> str:
    """Интерпретатор окружения проекта (``.venv``), иначе — текущий."""
    for rel in ((".venv", "Scripts", "python.exe"), (".venv", "bin", "python")):
        p = Path(repo, *rel)
        if p.exists():
            return str(p)
    return sys.executable


def test_argv(python: str, paths=(), timeout: int = 300) -> list[str]:
    return [python, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--timeout={int(timeout)}", *paths]


# переменные, которые получают тесты задачи (безопасный промежуточный режим, S-23 §4): только системные и
# языковые; секреты, токены, сокеты агентов SSH, учётные данные облаков и Git в окружение тестов не попадают
ENV_ALLOW = {"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "OS", "NUMBER_OF_PROCESSORS",
             "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER", "PROCESSOR_LEVEL", "PROCESSOR_REVISION",
             "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TZ", "SHELL", "TERM", "DISPLAY", "WAYLAND_DISPLAY",
             "XDG_RUNTIME_DIR", "QT_QPA_PLATFORM", "QT_QPA_FONTDIR", "PYTHONUTF8", "PYTHONIOENCODING",
             "VIRTUAL_ENV", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"}
SECRETISH = re.compile(r"(?i)(token|secret|password|passwd|api[_-]?key|credential|auth|cookie|session|private)")


def test_env(base: dict | None = None, home: str | None = None) -> dict:
    """Окружение тестов задачи: только переменные из ``ENV_ALLOW`` (без секретов и профиля DKP OS);
    домашний каталог, данные приложений и временные файлы — во временном каталоге прогона ``home``."""
    src = dict(os.environ if base is None else base)
    env = {k: v for k, v in src.items() if k.upper() in ENV_ALLOW and not SECRETISH.search(k)}
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if home:
        for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                  "XDG_CACHE_HOME", "XDG_STATE_HOME", "TEMP", "TMP", "TMPDIR"):
            env[k] = home
    return env


_COUNT = re.compile(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)")
_FAILED = re.compile(r"^(?:FAILED|ERROR) (\S+)", re.M)


def parse_pytest(output: str, exit_code: int) -> dict:
    """Итог прогона pytest: счётчики, проваленные тесты, хвост вывода."""
    lines = [ln for ln in output.splitlines() if ln.strip()]
    summary = next((ln.strip("= ").strip() for ln in reversed(lines) if _COUNT.search(ln)), "")
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    for n, kind in _COUNT.findall(summary):
        key = {"error": "errors", "errors": "errors"}.get(kind, kind)
        if key in counts:
            counts[key] = int(n)
    return {"ok": exit_code == 0, "exit_code": exit_code, **counts, "summary": summary,
            "failed_tests": _FAILED.findall(output)[:50], "output_tail": output[-TAIL:]}
