# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Манифест подключаемого модуля ``dkp-plugin.json`` (контракт 14 «Plugin Lifecycle», A9).

Только описание и проверка — **без механики загрузки** (она — Phase 7, D5): какие службы и версии
контрактов нужны модулю, какие пространства имён он займёт, какие права запросит, как изолирован.
Включение — только решением пользователя: ``default_enabled`` обязан быть ``false``.

Схема данных — ``docs/contracts/dkp-plugin.schema.json`` (``$id`` с версией); эта проверка — источник
истины, тест сверяет их.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .api import API, ApiInfo, ContractError, version_matches
from .storage import HOST_NAMESPACES

CONTRACT_VERSION = "1.0"
MANIFEST_VERSION = "1.0"
STATES = ("discovered", "verified", "enabled", "active", "disabled", "uninstalled")
REQUIRED = ("id", "name", "version", "license", "requires", "entry", "namespaces", "permissions", "isolation",
            "default_enabled")
ISOLATION = ("in-process-ui", "out-of-process")
PLUGIN_ID = re.compile(r"^[a-z][a-z0-9-]{1,63}$")
NS = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
ENTRY = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$")
PERMISSION = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*(:[\w.*/-]+)?$")
# пространства имён хоста: подсистема не может их занять
RESERVED_COMMANDS = frozenset({"agent", "app", "book", "code", "debug", "doc", "edit", "file", "git", "help", "latex",
                               "pdf", "palette", "settings", "tab", "terminal", "text", "tools", "view", "window",
                               "workspace"})
RESERVED_EVENTS = frozenset({"agent", "app", "command", "document", "git", "tab", "task", "workspace"})
MAX_MANIFEST = 64 * 1024


def check_manifest(data) -> list[str]:
    """Список нарушений (пустой — манифест корректен)."""
    if not isinstance(data, dict):
        return ["манифест — объект JSON"]
    problems = [f"нет поля {k!r}" for k in REQUIRED if k not in data]
    if problems:
        return problems
    if not isinstance(data["id"], str) or not PLUGIN_ID.match(data["id"]):
        problems.append("id: строчные латинские буквы, цифры и дефис")
    for k in ("name", "version", "license"):
        if not isinstance(data[k], str) or not data[k].strip():
            problems.append(f"{k}: непустая строка")
    req = data["requires"]
    if not isinstance(req, dict) or not isinstance(req.get("dkp_api"), dict) or not req["dkp_api"]:
        problems.append("requires.dkp_api: объект {контракт: условие версии}")
    else:
        for name, spec in req["dkp_api"].items():
            try:
                version_matches("1.0", spec)
            except ValueError:
                problems.append(f"requires.dkp_api.{name}: недопустимое условие {spec!r}")
    opt = data.get("optional", {})
    if not isinstance(opt, dict):
        problems.append("optional: объект {контракт: условие версии}")
    else:
        for name, spec in opt.items():
            try:
                version_matches("1.0", spec)
            except ValueError:
                problems.append(f"optional.{name}: недопустимое условие {spec!r}")
    if not isinstance(data["entry"], str) or not ENTRY.match(data["entry"]):
        problems.append("entry: 'модуль:функция'")
    ns = data["namespaces"]
    if not isinstance(ns, dict) or not ns:
        problems.append("namespaces: объект {commands, events, data}")
    else:
        for kind, value in ns.items():
            if kind not in ("commands", "events", "data") or not isinstance(value, str) or not NS.match(value):
                problems.append(f"namespaces.{kind}: недопустимое значение")
                continue
            reserved = {"commands": RESERVED_COMMANDS, "events": RESERVED_EVENTS, "data": HOST_NAMESPACES}[kind]
            if value in reserved:
                problems.append(f"namespaces.{kind}: {value!r} занято хостом")
    perms = data["permissions"]
    if not isinstance(perms, list) or not all(isinstance(p, str) and PERMISSION.match(p) for p in perms):
        problems.append("permissions: список строк вида 'операция.действие[:ресурс]'")
    if data["isolation"] not in ISOLATION:
        problems.append(f"isolation: одно из {ISOLATION}")
    if data["default_enabled"] is not False:
        problems.append("default_enabled: только false — включает пользователь")
    return problems


def load_manifest(path) -> dict:
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as e:
        raise ContractError("not_found", f"манифест не прочитан: {type(e).__name__}") from None
    if len(raw) > MAX_MANIFEST:
        raise ContractError("invalid_params", "манифест слишком велик")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ContractError("invalid_params", "манифест — не JSON в UTF-8") from None
    problems = check_manifest(data)
    if problems:
        raise ContractError("invalid_params", "; ".join(problems), problems)
    return data


def compatible(manifest: dict, api: ApiInfo | None = None) -> tuple[bool, list[str]]:
    """Совместимы ли требуемые версии контрактов с хостом (CT-PLG-001). Необязательные службы с
    несовместимой версией просто не выдаются модулю."""
    api = api or API
    reasons = []
    for name, spec in manifest["requires"]["dkp_api"].items():
        have = api.version(name)
        if have is None:
            reasons.append(f"{name}: контракта нет в хосте")
        elif not version_matches(have, spec):
            reasons.append(f"{name}: нужно {spec}, у хоста {have}")
    return not reasons, reasons
