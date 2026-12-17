# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Профили подключения внешних моделей (S-28 §3.1): что подключено и как, без ключей.

Профиль хранится в настройках DKP OS (``agents/api_profiles``); ключ — только в хранилище секретов DKP OS
под именем ``aimodels.<id профиля>``: ни в настройках, ни в резервной копии, ни в журналах его нет.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields

from ...utils import settings
from .adapters import ADAPTERS

SETTINGS_KEY = "agents/api_profiles"
SECRET_NS = "aimodels"
AUTH = ("bearer", "x-api-key", "x-goog-api-key", "none")
REASONING = ("", "low", "medium", "high")
_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_SECRETISH = re.compile(r"(key|token|secret|password)", re.I)


@dataclass
class ModelProfile:
    id: str
    name: str
    adapter: str
    base_url: str
    model: str = ""
    auth: str = "bearer"
    temperature: float | None = None
    max_output_tokens: int = 4096
    reasoning: str = ""
    api_version: str = ""
    timeout: float = 120.0
    max_requests: int = 8          # запросов генерации за один ход (цикл инструментов)
    budget_usd: float | None = None
    price_in: float | None = None  # USD за 1 млн входных токенов; None — цена неизвестна
    price_out: float | None = None
    tools: bool = True             # модель поддерживает вызов инструментов (иначе — только чат)
    allow_private: bool = False    # локальная или частная сеть (явная политика профиля)
    extra: dict = field(default_factory=dict)

    @property
    def secret_key(self) -> str:
        return f"{SECRET_NS}.{self.id}"

    def validate(self) -> str:
        """Пустая строка — профиль корректен, иначе — причина."""
        if not _ID.match(self.id or ""):
            return "идентификатор профиля: латиница, цифры, «-», «_»"
        if not (self.name or "").strip():
            return "нет названия профиля"
        if self.adapter not in ADAPTERS:
            return f"неизвестный тип API: {self.adapter}"
        if self.auth not in AUTH:
            return f"неизвестный способ аутентификации: {self.auth}"
        if self.reasoning not in REASONING:
            return "рассуждение: low, medium, high или пусто"
        if not (self.model or "").strip():
            return "не указан Model ID"
        if not 1 <= int(self.max_requests) <= 50:
            return "запросов за ход: от 1 до 50"
        if not 1 <= float(self.timeout) <= 1800:
            return "таймаут: от 1 до 1800 секунд"
        if self.temperature is not None and not 0 <= float(self.temperature) <= 2:
            return "температура: от 0 до 2"
        if any(_SECRETISH.search(str(k)) for k in (self.extra or {})):
            return "ключи и токены в профиль не записываются — только в хранилище секретов"
        from ...core import egress
        try:
            egress.endpoint(self.base_url, self.allow_private)
        except egress.EgressError as e:
            return e.message
        return ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ModelProfile":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in known})


def slug(name: str, taken=()) -> str:
    base = re.sub(r"[^a-z0-9_-]+", "-", (name or "").lower()).strip("-_")[:40] or "model"
    if not base[0].isalnum():
        base = "m" + base
    out, n = base, 2
    while out in taken:
        out, n = f"{base}-{n}", n + 1
    return out


def load() -> list[ModelProfile]:
    raw = settings().value(SETTINGS_KEY, "")
    try:
        items = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        items = []
    out = []
    for d in items if isinstance(items, list) else []:
        try:
            p = ModelProfile.from_dict(d)
        except TypeError:
            continue
        if not p.validate():
            out.append(p)
    return out


def save(profiles: list[ModelProfile]):
    for p in profiles:
        problem = p.validate()
        if problem:
            raise ValueError(problem)
    settings().setValue(SETTINGS_KEY, json.dumps([p.to_dict() for p in profiles], ensure_ascii=False))


def get(profile_id: str) -> ModelProfile | None:
    return next((p for p in load() if p.id == profile_id), None)


def upsert(profile: ModelProfile):
    items = load()
    for k, p in enumerate(items):
        if p.id == profile.id:
            items[k] = profile
            break
    else:
        items.append(profile)
    save(items)


def remove(profile_id: str):
    save([p for p in load() if p.id != profile_id])
