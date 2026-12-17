# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Проверка лицензий фактического дистрибутива (D-060, S-21 §2): инструмент ``tools/license_check.py``
и реестр компонентов отдельного процесса ``core/components.py``."""
import importlib.util
import sys
from pathlib import Path

import pytest

from dkpreadeditor.core import components

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("license_check", ROOT / "tools" / "license_check.py")
lc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lc)


def test_installed_distribution_has_no_license_problems():
    problems, rows = lc.check()
    assert problems == [], problems
    names = {lc.norm(r[0]) for r in rows}
    assert {"pyside6", "pymupdf", "debugpy", "python-lsp-server"} <= names
    debugpy = next(r for r in rows if lc.norm(r[0]) == "debugpy")
    assert debugpy[4] == "процесс"


def test_license_classification():
    assert lc.classify("MIT") == "compatible"
    assert lc.classify("LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only") == "compatible"
    assert lc.classify("Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License") == "compatible"
    assert lc.classify("EPL-1.0") == "incompatible"
    assert lc.classify("Proprietary") == "incompatible"
    assert lc.classify("") == "unknown" and lc.classify("Some License") == "unknown"


def test_process_only_component_imported_into_dkp_os_is_reported(monkeypatch):
    fake = components.ExternalComponent("qt", "Qt", "—", "—", "EPL-1.0", distribution="PySide6",
                                        module="PySide6", never_import=True, source="x")
    monkeypatch.setattr(components, "COMPONENTS", components.COMPONENTS + (fake,))
    problems, _ = lc.check()
    assert any("pyside6" in p and "импортируется" in p for p in problems)


def test_component_registry_declares_debugpy_as_replaceable_process():
    c = components.get("debugpy")
    assert c.never_import and c.replace_setting == "debug/adapter/python" and c.source
    assert "debugpy/ThirdPartyNotices.txt" in c.notices
    assert "debugpy" not in sys.modules                    # find_spec верхнего пакета не импортирует его
    assert c.available() is (importlib.util.find_spec("debugpy") is not None)


@pytest.mark.parametrize("cid", [c.id for c in components.COMPONENTS])
def test_every_component_has_protocol_and_license(cid):
    c = components.get(cid)
    assert c.protocol and c.license and (c.module or c.command)
