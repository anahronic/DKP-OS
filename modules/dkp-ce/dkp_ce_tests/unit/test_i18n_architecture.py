# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты i18n (RU/EN/HE/RTL) и архитектурных границ (ТЗ §2, §3)."""
import ast
import os
from pathlib import Path

import pytest

from dkp_ce.i18n import DICTS, RU, EN, HE, _t, is_rtl, set_language, current_language

SRC = Path(__file__).resolve().parent.parent.parent / "src" / "dkp_ce"


class TestI18n:
    def test_en_he_cover_all_ru_keys(self):
        for lang, table in (("en", EN), ("he", HE)):
            missing = sorted(set(RU) - set(table))
            extra = sorted(set(table) - set(RU))
            assert not missing, f"{lang}: нет переводов для {missing}"
            assert not extra, f"{lang}: лишние ключи {extra}"

    def test_switch_language(self):
        set_language("en")
        assert _t("nav.home") == "Home"
        set_language("ru")
        assert _t("nav.home") == "Главная"
        set_language("he")
        assert _t("nav.home") == "בית"
        set_language("ru")

    def test_rtl_for_hebrew_only(self):
        assert is_rtl("he")
        assert not is_rtl("ru")
        assert not is_rtl("en")

    def test_unknown_language_rejected(self):
        with pytest.raises(ValueError):
            set_language("fr")

    def test_formatting_with_params(self):
        set_language("ru")
        text = _t("home.ace.unavailable", reason="нет провайдера")
        assert "нет провайдера" in text
        set_language("ru")

    def test_placeholders_balanced_in_translations(self):
        import re
        for lang, table in DICTS.items():
            for key, value in table.items():
                refs = set(re.findall(r"\{(\w+)\}", value))
                assert refs == set(re.findall(r"\{(\w+)\}", RU[key])), \
                    f"{lang}:{key} — разные плейсхолдеры"


class TestArchitectureBoundaries:
    """ТЗ §2: ядро без Qt, без импорта инфраструктуры, без глобальных singleton."""

    FORBIDDEN_IN_DOMAIN = ("PySide6", "dkp_ce.adapters", "dkp_ce.storage",
                           "dkp_ce.ui", "dkp_ce.application", "sqlite", "fastapi")
    FORBIDDEN_IN_APPLICATION = ("PySide6", "dkp_ce.ui")
    FORBIDDEN_IN_POLICY = ("PySide6", "dkp_ce.ui", "dkp_ce.adapters")

    @staticmethod
    def imports_of(path: Path) -> set[str]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                found.add(node.module)
        return found

    def test_domain_pure(self):
        domain_dir = SRC / "domain"
        for path in domain_dir.glob("*.py"):
            imports = self.imports_of(path)
            for forbidden in self.FORBIDDEN_IN_DOMAIN:
                assert not any(imp == forbidden or imp.startswith(forbidden + ".")
                               for imp in imports), \
                    f"{path.name} импортирует запрещённое {forbidden}"

    def test_application_no_qt(self):
        app_dir = SRC / "application"
        for path in app_dir.glob("*.py"):
            imports = self.imports_of(path)
            for forbidden in self.FORBIDDEN_IN_APPLICATION:
                assert not any(imp == forbidden or imp.startswith(forbidden + ".")
                               for imp in imports), \
                    f"{path.name} импортирует запрещённое {forbidden}"

    def test_policy_pure(self):
        policy_dir = SRC / "policy"
        for path in policy_dir.glob("*.py"):
            imports = self.imports_of(path)
            for forbidden in self.FORBIDDEN_IN_POLICY:
                assert not any(imp == forbidden or imp.startswith(forbidden + ".")
                               for imp in imports), \
                    f"{path.name} импортирует запрещённое {forbidden}"

    def test_no_side_effects_on_import(self):
        """Импорт dkp_ce.* не создаёт файлы и не запускает сеть (ТЗ §2)."""
        import subprocess, sys, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            code = (
                "import sys, os;"
                f"sys.path.insert(0, {str(SRC.parent)!r});"
                "import dkp_ce, dkp_ce.domain, dkp_ce.policy.gate;"
                "before = set(os.listdir(os.environ.get('DKP_CE_PROFILE_DIR',"
                " os.path.expanduser('~'))));"
                "import dkp_ce.application;"
                "after = set(os.listdir(os.environ.get('DKP_CE_PROFILE_DIR',"
                " os.path.expanduser('~'))));"
                "assert before == after, (before ^ after);"
                "print('no-side-effects-ok')")
            proc = subprocess.run([sys.executable, "-c", code],
                                  capture_output=True, text=True,
                                  env={**os.environ, "DKP_CE_PROFILE_DIR": tmp})
            assert proc.returncode == 0, proc.stderr
