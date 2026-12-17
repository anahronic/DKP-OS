# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.11 — иврит и раскладка справа налево."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dkpreadeditor import i18n, lang_he

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def hebrew(monkeypatch):
    monkeypatch.setattr(i18n, "_lang", "he")
    monkeypatch.setattr(i18n, "_tables", None)
    yield
    monkeypatch.setattr(i18n, "_tables", None)


def test_hebrew_exact_template_and_english_fallback(hebrew):
    from dkpreadeditor.lang_en import STRINGS as EN
    assert i18n._t("Сохранить") == "שמירה"
    assert i18n._t("Файл не найден:\nC:/x.pdf") == "הקובץ לא נמצא:\nC:/x.pdf"
    untranslated = next(k for k in EN if k not in lang_he.STRINGS and "{" not in k)
    assert i18n._t(untranslated) == EN[untranslated]       # резерв — английский, а не русский
    assert i18n._t("Совсем новая строка") == "Совсем новая строка"
    assert i18n.is_rtl() and not i18n.is_rtl("en") and i18n.LANGUAGES["he"] == "עברית"


def test_every_command_and_menu_title_is_translated(main_window):
    """Все команды реестра и заголовки меню имеют перевод на иврит (исходные строки — русские)."""
    from dkpreadeditor.core.commands import REGISTRY
    missing = [c.title for c in REGISTRY.list() if c.title not in lang_he.STRINGS]
    menus = [a.text() for a in main_window.menuBar().actions() if a.text() not in lang_he.STRINGS]
    assert missing == [] and menus == [], (missing, menus)


def test_hebrew_strings_are_hebrew():
    heb = __import__("re").compile("[֐-׿]")
    for k, v in lang_he.STRINGS.items():
        if k.strip("&…. ") not in ("Word", "PDF", "Git"):   # названия программ не переводятся
            assert heb.search(v), (k, v)


_RUN = """
import sys
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication
_e = QApplication.exec
def _x(*_):
    QTimer.singleShot(800, QApplication.quit)
    return _e()
QApplication.exec = _x
sys.argv = ["main.py"]
import main
try:
    main.main()
except SystemExit:
    pass
app = QApplication.instance()
w = next(x for x in app.topLevelWidgets() if x.metaObject().className() == "MainWindow")
print("DIR", app.layoutDirection() == Qt.RightToLeft, "|", w.menuBar().actions()[0].text())
"""


def test_application_starts_in_hebrew_rtl(tmp_path):
    prof = tmp_path / "profile"
    prof.mkdir()
    (prof / "settings.ini").write_text("[ui]\nlanguage=he\n", encoding="utf-8")
    env = dict(os.environ, DKP_PROFILE_DIR=str(prof), QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-c", _RUN], cwd=ROOT, env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=90)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "Traceback" not in r.stderr, r.stderr[-2000:]
    assert "DIR True | &קובץ" in r.stdout, r.stdout
