# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Скрытие конфиденциальных данных в результатах, журналах и аудите (SECURITY_MODEL.md).

* ``redact(value)`` — значения ключей вида ``token``, ``password``, ``secret``… и закрытые ключи PEM
  заменяются на ``***`` (результаты команд для агентов, MCP);
* ``minimal(metadata)`` — для аудита: только короткие метаданные; содержимое документов (``content``,
  ``text``, ``prompt``…) заменяется описанием типа и длины, секреты скрываются, глубина и размер
  ограничены (контракт 12, CT-AUD-002).

Значения секретов из хранилища (``core/secrets``) регистрируются ``register_secret`` и заменяются на
``***`` везде, где проходят ``redact`` и ``minimal`` (журналы, аудит, ответы агентам, диагностика).

Модуль не импортирует Qt.
"""
from __future__ import annotations

import re
import threading

SECRET_KEY = re.compile(r"(?i)(token|secret|password|passphrase|passwd|api[_-]?key|authorization|cookie|"
                        r"private[_-]?key|credential)")
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)
CONTENT_KEY = re.compile(r"(?i)^(content|text|body|data|prompt|message|input|output|source|code|diff|params|"
                         r"arguments|expression|stdin|stdout|stderr)$")
MAX_STR = 256
MAX_ITEMS = 32
MAX_DEPTH = 3
MIN_SECRET = 4                     # короче — не регистрируется (иначе скрывались бы обычные слова)
_SECRETS: set[str] = set()
_LOCK = threading.Lock()


def register_secret(value: str) -> None:
    if isinstance(value, str) and len(value) >= MIN_SECRET:
        with _LOCK:
            _SECRETS.add(value)


def forget_secrets() -> None:
    with _LOCK:
        _SECRETS.clear()


def scrub(text: str) -> str:
    """Заменить зарегистрированные значения секретов и закрытые ключи PEM на ``***``."""
    if not isinstance(text, str):
        return text
    text = PRIVATE_KEY.sub("***", text)
    with _LOCK:
        known = sorted(_SECRETS, key=len, reverse=True)
    for s in known:
        if s in text:
            text = text.replace(s, "***")
    return text


def redact(value, depth=0):
    """Скрыть конфиденциальные значения (структура сохраняется)."""
    if depth > 20:
        return "…"
    if isinstance(value, dict):
        return {k: ("***" if isinstance(k, str) and SECRET_KEY.search(k) and v not in (None, "", [], {})
                    else redact(v, depth + 1)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, depth + 1) for v in value]
    if isinstance(value, str):
        return scrub(value)
    return value


def _describe(v) -> str:
    n = len(v) if hasattr(v, "__len__") else 0
    return f"<{type(v).__name__}:{n}>"


def minimal(value, depth=0):
    """Минимальные метаданные для аудита: без содержимого, без секретов, ограниченного размера."""
    if depth > MAX_DEPTH:
        return _describe(value)
    if isinstance(value, dict):
        out = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= MAX_ITEMS:
                out["…"] = f"+{len(value) - MAX_ITEMS}"
                break
            k = str(k)[:64]
            if SECRET_KEY.search(k):
                out[k] = "***" if v not in (None, "", [], {}) else v
            elif CONTENT_KEY.match(k) and not isinstance(v, (bool, int, float, type(None))):
                out[k] = _describe(v)
            else:
                out[k] = minimal(v, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        items = [minimal(v, depth + 1) for v in value[:MAX_ITEMS]]
        if len(value) > MAX_ITEMS:
            items.append(f"+{len(value) - MAX_ITEMS}")
        return items
    if isinstance(value, str):
        value = scrub(value)
        return value if len(value) <= MAX_STR else value[:MAX_STR] + "…"
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return _describe(value) if hasattr(value, "__len__") else str(value)[:MAX_STR]
