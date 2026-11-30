"""Перевод интерфейса. Исходный язык — русский; строки интерфейса в коде обёрнуты в _t(...).

Для английского используются словари из lang_en.py: STRINGS — точные строки, TEMPLATES — шаблоны
f-строк, где {0}, {1}… — подставляемые значения (порядок в переводе может быть любым).
"""
import re

from PySide6.QtCore import QSettings

LANGUAGES = {"ru": "Русский", "en": "English"}
_CYR = re.compile("[А-Яа-яЁё]")
_lang = QSettings("DKPReadEditor", "DKPReadEditor").value("ui/language", "ru")
if _lang not in LANGUAGES:
    _lang = "ru"
_exact = None
_patterns = None


def language():
    return _lang


def _load():
    global _exact, _patterns
    _exact, _patterns = {}, []
    try:
        from .lang_en import STRINGS, TEMPLATES
    except ImportError:
        return
    _exact.update(STRINGS)
    for key, value in TEMPLATES.items():
        parts = re.split(r"\{(\d+)\}", key)
        rx, order = [], []
        for k, part in enumerate(parts):
            if k % 2 == 0:
                rx.append(re.escape(part))
            else:
                rx.append(f"(?P<g{part}>.*?)")
                order.append(int(part))
        literal = len("".join(parts[0::2]))
        _patterns.append((literal, re.compile("^" + "".join(rx) + "$", re.S), value))
    _patterns.sort(key=lambda x: -x[0])


def _t(s):
    """Переводит строку интерфейса на выбранный язык (для русского возвращает как есть)."""
    if _lang == "ru" or not isinstance(s, str) or not s:
        return s
    if _exact is None:
        _load()
    r = _exact.get(s)
    if r is not None:
        return r
    if not _CYR.search(s):
        return s
    for _, rx, value in _patterns:
        m = rx.match(s)
        if m:
            groups = {int(k[1:]): v for k, v in m.groupdict().items()}
            try:
                return value.format(*[groups.get(i, "") for i in range(max(groups) + 1 if groups else 0)])
            except (IndexError, KeyError, ValueError):
                return s
    return s
