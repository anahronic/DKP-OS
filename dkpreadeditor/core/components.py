# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Реестр внешних вычислительных компонентов, работающих **отдельными процессами** (D-060, S-21 §2).

Каждый компонент:
* независим и заменяем: командную строку можно переопределить настройкой ``replace_setting``;
* необязателен: без него отключается только его функция, остальная DKP OS работает;
* граница — процесс и стандартный протокол (DAP, LSP, CLI); его модули не импортируются в процесс
  DKP OS, если ``never_import`` (проверяется тестом и ``tools/license_check.py``).

Без Qt: реестр читают и программа, и инструменты проверки выпуска.
"""
from __future__ import annotations

import importlib.util
import shutil
from dataclasses import dataclass


@dataclass(frozen=True)
class ExternalComponent:
    id: str
    name: str
    function: str                    # что даёт пользователю
    protocol: str                    # граница взаимодействия
    license: str
    distribution: str = ""           # пакет PyPI, если ставится вместе с DKP OS
    module: str = ""                 # модуль, запускаемый ``python -m`` (не импортируется DKP OS)
    command: str = ""                # исполняемый файл, если компонент — внешняя программа
    replace_setting: str = ""        # настройка, заменяющая командную строку
    never_import: bool = False       # лицензия несовместима со связыванием: только отдельный процесс
    notices: tuple = ()              # файлы уведомлений внутри пакета, которые сохраняются при поставке
    source: str = ""                 # где получить исходный код (обязательство лицензии)
    bundled: bool = True             # ставится вместе с DKP OS (иначе — пользователем)

    def available(self) -> bool:
        if self.module:
            return importlib.util.find_spec(self.module.split(".")[0]) is not None
        if self.command:
            return shutil.which(self.command) is not None
        return False


COMPONENTS = (
    ExternalComponent(
        "debugpy", "debugpy", "отладка программ Python", "Debug Adapter Protocol (stdio)",
        "MIT; вложенный pydevd — EPL-1.0", distribution="debugpy", module="debugpy.adapter",
        replace_setting="debug/adapter/python", never_import=True,
        notices=("debugpy/ThirdPartyNotices.txt",),
        source="https://github.com/microsoft/debugpy (v1.8.22); https://github.com/fabioz/PyDev.Debugger"),
    ExternalComponent(
        "pylsp", "python-lsp-server", "языковой сервер Python", "Language Server Protocol (stdio)",
        "MIT (Jedi, pyflakes — MIT; docstring-to-markdown — LGPL-2.1-or-later)",
        distribution="python-lsp-server", module="pylsp", replace_setting="lsp/server/python",
        source="https://github.com/python-lsp/python-lsp-server"),
    ExternalComponent(
        "tectonic", "Tectonic", "компиляция LaTeX", "командная строка", "MIT", command="tectonic",
        bundled=False, source="https://github.com/tectonic-typesetting/tectonic"),
    ExternalComponent(
        "git", "Git", "встроенный Git", "командная строка", "GPL-2.0-only", command="git", bundled=False,
        source="https://git-scm.com"),
    ExternalComponent(
        "claude", "Claude Code CLI", "агент Claude Code", "командная строка, stream-json, MCP",
        "проприетарная (Anthropic)", command="claude", bundled=False),
    ExternalComponent(
        "codex", "Codex CLI", "агент Codex", "командная строка, JSON-RPC (App Server)", "Apache-2.0",
        command="codex", bundled=False, source="https://github.com/openai/codex"),
)

BY_ID = {c.id: c for c in COMPONENTS}


def get(component_id: str) -> ExternalComponent:
    return BY_ID[component_id]
