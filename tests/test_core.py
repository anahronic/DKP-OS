# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""История версий, изолированный профиль, перевод интерфейса, утилиты."""
import os
import time

import pytest
from PySide6.QtCore import QSettings

from dkpreadeditor import history, i18n, profile, utils


# --------------------------------------------------------------- профиль
def test_tests_run_in_isolated_profile(profile_dir):
    assert profile.is_isolated()
    s = utils.settings()
    s.setValue("test/ключ", "значение")
    s.sync()
    assert s.format() == QSettings.IniFormat
    assert (profile_dir / "settings.ini").exists()
    assert utils.data_dir() == profile_dir / "data"
    assert utils.signatures_dir().is_relative_to(profile_dir)


def test_default_profile_is_unchanged(monkeypatch):
    monkeypatch.delenv(profile.ENV_VAR)
    assert not profile.is_isolated()
    s = profile.qsettings()  # только чтение свойств, ничего не записываем
    assert s.format() == QSettings.NativeFormat
    assert (s.organizationName(), s.applicationName()) == ("DKPReadEditor", "DKPReadEditor")


# --------------------------------------------------------------- история
def test_history_records_distinct_versions(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("v1", encoding="utf-8")
    h = history.History(str(tmp_path))
    assert h.record(str(f), "open")
    assert not h.record(str(f), "save")  # содержимое не изменилось
    f.write_text("v2 ✓", encoding="utf-8")
    assert h.record(str(f), "save")
    vs = h.versions(str(f))
    assert [v[2] for v in vs] == ["save", "open"]
    assert h.data(vs[0][0]) == "v2 ✓".encode("utf-8")
    assert h.data(vs[1][0]) == b"v1"
    assert (tmp_path / history.DB_NAME).exists()


def test_history_merges_close_autosaves(tmp_path):
    f = tmp_path / "a.txt"
    h = history.History(str(tmp_path))
    for k in range(3):
        f.write_text(f"auto {k}", encoding="utf-8")
        assert h.record(str(f), "auto")
    vs = h.versions(str(f))
    assert len(vs) == 1
    assert h.data(vs[0][0]) == b"auto 2"


def test_history_delete(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x", encoding="utf-8")
    h = history.History(str(tmp_path))
    h.record(str(f))
    vid = h.versions(str(f))[0][0]
    h.delete(vid)
    assert h.versions(str(f)) == []


# --------------------------------------------------------------- перевод
def test_russian_is_source_language(monkeypatch):
    monkeypatch.setattr(i18n, "_lang", "ru")
    assert i18n._t("Сохранить как") == "Сохранить как"


def test_english_translation_exact_and_template(monkeypatch):
    from dkpreadeditor.lang_en import STRINGS, TEMPLATES
    monkeypatch.setattr(i18n, "_lang", "en")
    monkeypatch.setattr(i18n, "_tables", None)
    key = next(k for k in STRINGS if "Сохранить" in k)
    assert i18n._t(key) == STRINGS[key]
    tpl = next(k for k in TEMPLATES if "{0}" in k)
    filled = tpl.replace("{0}", "42").replace("{1}", "7").replace("{2}", "x")
    out = i18n._t(filled)
    assert out != filled and not i18n._CYR.search(out)


def test_untranslated_latin_text_passthrough(monkeypatch):
    monkeypatch.setattr(i18n, "_lang", "en")
    assert i18n._t("PDF") == "PDF"


# --------------------------------------------------------------- утилиты
@pytest.mark.parametrize("text,count,expected", [
    ("1-3, 5", 10, [0, 1, 2, 4]),
    ("8-", 10, [7, 8, 9]),
    ("-2", 10, [0, 1]),
    ("3-1", 10, [0, 1, 2]),
    ("2 2 2", 10, [1]),
])
def test_parse_page_ranges(text, count, expected):
    assert utils.parse_page_ranges(text, count) == expected


@pytest.mark.parametrize("bad", ["abc", "", "20-30"])
def test_parse_page_ranges_errors(bad):
    with pytest.raises(ValueError):
        utils.parse_page_ranges(bad, 10)
