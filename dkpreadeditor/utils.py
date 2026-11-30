"""Общие утилиты: пути, шрифты, настройки."""
import os
import re
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor
from .i18n import _t
from . import profile

APP_NAME = "DKPReadEditor"
APP_VERSION = "1.4.1"


def data_dir() -> Path:
    iso = profile.profile_dir()
    if iso is not None:  # изолированный профиль (тесты, Development) — см. profile.py
        base = iso / "data"
        base.mkdir(parents=True, exist_ok=True)
        return base
    root = Path(os.environ.get("APPDATA", str(Path.home())))
    base = root / "DKPReadEditor"
    old = root / "PDFStudio"  # данные прежней версии (PDF Studio)
    if not base.exists() and old.exists():
        try:
            old.rename(base)
        except OSError:
            pass
    base.mkdir(parents=True, exist_ok=True)
    return base


def signatures_dir() -> Path:
    d = data_dir() / "signatures"
    d.mkdir(exist_ok=True)
    return d


def certificates_dir() -> Path:
    d = data_dir() / "certificates"
    d.mkdir(exist_ok=True)
    return d


def _find_font(names):
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for n in names:
        p = fonts / n
        if p.exists():
            return str(p)
    return None


# Шрифт с кириллицей для вставляемого текста и штампов цифровой подписи
FONT_FILE = _find_font(["arial.ttf", "segoeui.ttf", "tahoma.ttf", "calibri.ttf"])


_migrated = False


def settings() -> QSettings:
    global _migrated
    s = profile.qsettings()
    if not _migrated:
        _migrated = True
        if profile.is_isolated():
            return s
        if not s.allKeys():  # перенос настроек прежней версии (PDF Studio)
            old = QSettings("PDFStudio", "PDFStudio")
            for k in old.allKeys():
                s.setValue(k, old.value(k))
    return s


def author_name() -> str:
    return settings().value("author", os.environ.get("USERNAME", _t("Пользователь")))


def rgb(c: QColor):
    return (c.redF(), c.greenF(), c.blueF())


def qcolor(t, default="#000000") -> QColor:
    if not t:
        return QColor(default)
    return QColor.fromRgbF(*t[:3])


def parse_page_ranges(text: str, count: int):
    """'1-3, 5, 8-' -> [0,1,2,4,7,...] (индексы с нуля)."""
    pages = []
    for part in re.split(r"[,;\s]+", text.strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d*)\s*-\s*(\d*)", part)
        if m:
            a = int(m.group(1)) if m.group(1) else 1
            b = int(m.group(2)) if m.group(2) else count
        elif part.isdigit():
            a = b = int(part)
        else:
            raise ValueError(_t(f"Неверный диапазон: {part}"))
        if a > b:
            a, b = b, a
        for p in range(max(a, 1), min(b, count) + 1):
            if p - 1 not in pages:
                pages.append(p - 1)
    if not pages:
        raise ValueError(_t("Не выбрано ни одной страницы"))
    return pages
