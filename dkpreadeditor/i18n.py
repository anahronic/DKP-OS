# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Перевод интерфейса. Исходный язык — русский; строки интерфейса в коде обёрнуты в _t(...).

Словари — модули ``lang_<код>.py``: STRINGS — точные строки, TEMPLATES — шаблоны f-строк, где {0},
{1}… — подставляемые значения (порядок в переводе может быть любым).

Цепочка резервных языков: строка, которой нет в словаре выбранного языка, ищется в следующем языке
цепочки (для иврита — английский), иначе возвращается исходная русская строка.
Языки письма справа налево перечислены в RTL_LANGUAGES. Для них ``main.py`` включает раскладку
интерфейса справа налево (DKP-DEV-001.11).
"""
import importlib
import re

from . import profile

LANGUAGES = {"ru": "Русский", "en": "English", "he": "עברית"}
RTL_LANGUAGES = {"he"}
FALLBACK = {"en": ["en"], "he": ["he", "en"]}
_CYR = re.compile("[А-Яа-яЁё]")
_lang = profile.qsettings().value("ui/language", "ru")
if _lang not in LANGUAGES:
    _lang = "ru"
_tables = None  # [(exact, patterns)] по цепочке языков


def language():
    return _lang


def is_rtl(lang=None) -> bool:
    return (lang or _lang) in RTL_LANGUAGES


def _compile(code):
    try:
        mod = importlib.import_module(f".lang_{code}", __package__)
    except ImportError:
        return None
    exact = dict(getattr(mod, "STRINGS", {}))
    patterns = []
    for key, value in getattr(mod, "TEMPLATES", {}).items():
        parts = re.split(r"\{(\d+)\}", key)
        rx = []
        for k, part in enumerate(parts):
            rx.append(re.escape(part) if k % 2 == 0 else f"(?P<g{part}>.*?)")
        literal = len("".join(parts[0::2]))
        patterns.append((literal, re.compile("^" + "".join(rx) + "$", re.S), value))
    patterns.sort(key=lambda x: -x[0])
    return exact, patterns


def _load():
    global _tables
    _tables = [t for t in (_compile(c) for c in FALLBACK.get(_lang, [_lang])) if t is not None]


def _apply(patterns, s):
    for _, rx, value in patterns:
        m = rx.match(s)
        if m:
            groups = {int(k[1:]): v for k, v in m.groupdict().items()}
            try:
                return value.format(*[groups.get(i, "") for i in range(max(groups) + 1 if groups else 0)])
            except (IndexError, KeyError, ValueError):
                return None
    return None


def _t(s):
    """Переводит строку интерфейса на выбранный язык (для русского возвращает как есть)."""
    if _lang == "ru" or not isinstance(s, str) or not s:
        return s
    if _tables is None:
        _load()
    for exact, _ in _tables:
        r = exact.get(s)
        if r is not None:
            return r
    if not _CYR.search(s):
        return s
    for _, patterns in _tables:
        r = _apply(patterns, s)
        if r is not None:
            return r
    return s
