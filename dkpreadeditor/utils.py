# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Общие утилиты: пути, шрифты, настройки."""
import os
import re
from pathlib import Path

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor
from .i18n import _t
from . import profile
from .core import platform

APP_NAME = "DKPReadEditor"
APP_VERSION = "1.6.0rc1"  # кандидат выпуска 1.6.0 (тег v1.6.0-rc.1); стабильный — после приёмки владельцем
APP_LICENSE = "AGPL-3.0-or-later"  # SPDX; решение основателя 2026-12-01 (ADR-0006, D-028)
SOURCE_URL = "https://github.com/anahronic/DKP-OS"
LICENSE_URL = "https://www.gnu.org/licenses/agpl-3.0.html"


def license_notice_html() -> str:
    """Уведомления о лицензии для окна «О программе» (GPLv3 §0 и §5d, AGPLv3 §13): авторское право,
    отсутствие гарантий, лицензия и где взять её текст и исходный код."""
    return ("<p>© 2026 DKP OS contributors · " + APP_LICENSE + "</p><p>"
            + _t("Свободная программа: её можно использовать, изучать, распространять и изменять на условиях "
                 "GNU Affero General Public License версии 3 или (по вашему выбору) любой более поздней версии.")
            + "<br>"
            + _t("Программа распространяется БЕЗ КАКИХ-ЛИБО ГАРАНТИЙ, в том числе без подразумеваемых гарантий "
                 "товарной пригодности и пригодности для определённой цели.")
            + f"</p><p>{_t('Текст лицензии')}: <a href='{LICENSE_URL}'>{LICENSE_URL}</a> (LICENSE)<br>"
            f"{_t('Исходный код')}: <a href='{SOURCE_URL}'>{SOURCE_URL}</a></p>")


def data_dir() -> Path:
    iso = profile.profile_dir()
    if iso is not None:  # изолированный профиль (тесты, Development) — см. profile.py
        base = iso / "data"
        base.mkdir(parents=True, exist_ok=True)
        return base
    root = platform.user_data_root()  # %APPDATA% на Windows (как в 1.4), XDG/macOS — на других ОС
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


# Шрифт с кириллицей для вставляемого текста и штампов цифровой подписи (поиск — core/platform.py)
FONT_FILE = platform.find_font()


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
    return settings().value("author", os.environ.get("USERNAME") or os.environ.get("USER") or _t("Пользователь"))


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
