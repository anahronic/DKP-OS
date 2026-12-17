# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Реестр поставщиков агента (S-28 §3, D-090): встроенные CLI-поставщики (Claude Code, Codex — с их
официальной авторизацией), профили внешних моделей через API (``adapters``, ``profiles``) и замороженный
локальный кодовый агент (виден, но недоступен — решение владельца, S-28 §3.3).

Поставщик из профиля — объект с интерфейсом модуля поставщика панели агента (``ID``, ``NAME``, ``MODES``,
``MODELS``, ``create_run`` …), поэтому панель работает с ним так же, как с Codex App Server.
"""
from __future__ import annotations

import dataclasses

from ...core.api import ContractError
from ...i18n import _t
from . import profiles
from .adapters import ADAPTERS, ApiError, register_adapter
from .run import ApiAgentRun

__all__ = ["ApiProvider", "FROZEN", "providers", "register_adapter", "profiles", "ADAPTERS"]

# заморожено по решению владельца (S-28 §3.3): видно в списке поставщиков, не выбирается, задач не получает
FROZEN = {"frozen:ace-local": ("Локальный кодовый агент DKP-ACE — заморожен",
                               "Заморожен по решению владельца (S-28 §3.3): не запускается, не скачивает модели и не "
                               "получает задач. Службы DKP-ACE для DKP Court, DKP-CE и сценариев работают как прежде.")}

CHAT_MODE = ("chat", "Только чат (без доступа к файлам)")
ASK_MODE = ("ask", "Спрашивать разрешение на каждое действие")


class ApiProvider:
    SERVER = True
    APPROVALS = True
    FILE_TOOLS = ("Write", "Edit")

    def __init__(self, profile: profiles.ModelProfile):
        self.profile = profile
        self.ID = f"api:{profile.id}"
        self.NAME = profile.name
        self.MODES = (ASK_MODE, CHAT_MODE) if profile.tools else (CHAT_MODE,)
        self.MODELS = ((profile.model, profile.model),)

    def find_executable(self):
        return "api"            # процесса нет: запросы идут из DKP OS

    def version(self, exe=None):
        a = ADAPTERS.get(self.profile.adapter)
        return f"{a.NAME if a else self.profile.adapter} · {self.profile.base_url}"

    @staticmethod
    def describe_tool(name, inp):
        from .. import claude
        if name == "LS":
            return _t("Смотрит папку ") + str((inp or {}).get("path", ""))
        return claude.describe_tool(name, inp)

    def secret_reader(self, panel, profile):
        def read():
            if profile.auth == "none":
                return ""
            core = getattr(getattr(panel, "studio", None), "win", None)
            store = getattr(getattr(core, "core", None), "secrets", None)
            if store is None:
                raise ApiError("secret_unavailable", _t("хранилище секретов DKP OS недоступно — запрос не выполнен"))
            try:
                return store.get(profile.secret_key, actor=f"agent:api-{profile.id}") or ""
            except ContractError as e:
                raise ApiError("secret_unavailable", _t("хранилище секретов: ") + e.message) from None
        return read

    def create_run(self, exe, opts, parent=None, tools=None):
        # Model ID — ровно тот, что выбран: другая модель не подставляется
        profile = dataclasses.replace(self.profile, model=(opts.model or self.profile.model).strip())
        run_provider = ApiProvider(profile)
        return ApiAgentRun(run_provider, opts, parent=parent, secret_reader=self.secret_reader(parent, profile),
                           tool_host=getattr(parent, "tools", None))


def builtin():
    from .. import claude, codex_app
    return {claude.ID: claude, codex_app.ID: codex_app}


def providers() -> dict:
    """Все выбираемые поставщики: встроенные и профили внешних моделей (порядок сохранения)."""
    out = dict(builtin())
    for p in profiles.load():
        out[f"api:{p.id}"] = ApiProvider(p)
    return out
