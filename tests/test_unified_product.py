# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""S-30 этап F (U-гейты продукта): одно приложение DKP OS со всеми подсистемами.

Graphics Studio, Audio Studio, DKP Court, DKP-CE и службы DKP-ACE включаются вместе с объявленными правами;
команды каждой — только в её пространстве имён, без пересечений; Graphics (в процессе, вкладка оболочки) и Audio
(отдельный процесс isolated) работают одновременно; отключение одной подсистемы не затрагивает остальные;
после отключения всех ядро (документы) работает; приложение работает и без необязательных подсистем."""
import os

import numpy as np
import pytest
from PySide6.QtWidgets import QMessageBox

MODULES = ["dkp-graphics", "dkp-as", "dkp-court", "dkp-ce", "dkp-ace"]


def _need_isolated(w):
    if not w.core.sandbox.levels()["isolated"]:
        reasons = "; ".join(c.reason for c in w.core.sandbox.capabilities() if c.level == "isolated")
        if "isolated" in os.environ.get("DKP_REQUIRE_SANDBOX", "").split():
            pytest.fail(f"isolated обязателен в CI, но недоступен: {reasons}")
        pytest.skip(f"PLATFORM: изолированная среда недоступна: {reasons}")


def _module_commands(reg, prefix):
    return {c.id for c in reg.list() if c.id.startswith(prefix + ".")}


def test_all_subsystems_in_one_application(main_window, dialogs, tmp_path):
    from dkpreadeditor.core.commands import REGISTRY
    w = main_window
    _need_isolated(w)
    w.modules.discover()
    # общий профиль тестов: начать с чистого состояния (подсистема могла остаться активной или failed после
    # тестов сбоев других наборов)
    for mid in MODULES:
        if mid in w.modules._handles:
            w.modules.deactivate(mid)
        if w.modules.get(mid).state == "failed":
            w.modules.reset(mid)
    before = {c.id for c in REGISTRY.list()}
    ns = {}
    try:
        for mid in MODULES:
            info = w.modules.get(mid)
            ns[mid] = info.manifest["namespaces"]["commands"]
            w.modules.enable(mid, list(info.manifest.get("permissions", [])))
            try:
                state = w.modules.activate(mid)["state"]
            except Exception as e:                            # noqa: BLE001 — show the module's own error
                pytest.fail(f"{mid} не активирован: {e}\n{w.modules.get(mid).error}")
            assert state == "active", (mid, w.modules.get(mid).error)
        added = {c.id for c in REGISTRY.list()} - before
        owners = {}
        for cid in added:
            owner = [mid for mid, prefix in ns.items() if cid.startswith(prefix + ".")]
            assert len(owner) == 1, (cid, owner)            # every new command belongs to exactly one subsystem
            owners.setdefault(owner[0], set()).add(cid)
        assert set(owners) == set(MODULES), owners           # each subsystem exposed its commands
        # Graphics (in-process tab) and Audio (isolated process) at the same time
        assert REGISTRY.execute("graphics.new", {"width": 64, "height": 48, "name": "Unified"}) is True
        tab = w.mtab
        assert tab is not None and tab.tab_kind == "graphics"
        st = REGISTRY.execute("as.status")
        assert st["native"] is True and st["state"] == "stopped"
        # disabling one subsystem leaves the others working
        w.modules.deactivate("dkp-as")
        assert not _module_commands(REGISTRY, "as")
        assert _module_commands(REGISTRY, "graphics") and _module_commands(REGISTRY, "court")
        assert w.tabs.indexOf(tab) >= 0                       # the graphics document is untouched
    finally:
        dialogs.answer = QMessageBox.Discard
        for i in reversed(range(w.tabs.count())):
            w.close_tab(i)
        for mid in MODULES:
            if mid in w.modules._handles:
                w.modules.deactivate(mid)
            w.modules.disable(mid)      # общий профиль тестов: модули не остаются включёнными
    for prefix in ns.values():
        assert not _module_commands(REGISTRY, prefix)         # nothing left behind
    # the core works without optional subsystems
    txt = tmp_path / "note.txt"
    txt.write_text("DKP OS", encoding="utf-8")
    t = w.open_path(str(txt))
    assert t is not None
