# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Окно «Зависимости» и проверка при запуске (S-26): пользователь не ставит библиотеки вручную; крупные группы —
с согласием после показа состава, размера и лицензий; сбой установки — с сообщением об откате."""
from dkpreadeditor.core.deps import Group
from dkpreadeditor.shell import deps_ui


class FakeDeps:
    def __init__(self):
        self.installed = False
        self.calls = []

    def groups(self):
        return [Group("core", "Основа", "r.txt", required=True),
                Group("ace-learning", "Обучение", "l.txt", consent=True, purpose="крупная группа")]

    def group(self, gid):
        return next(g for g in self.groups() if g.id == gid)

    def status(self, gid):
        ok = gid == "core" or self.installed
        items = [{"name": "torch", "wanted": "2.15.0", "installed": None if not ok else "2.15.0",
                  "state": "ok" if ok else "missing"}] if gid != "core" else []
        return {"satisfied": ok, "items": items, "missing": [] if ok else ["torch"]}

    def missing_required(self):
        return []

    def plan(self, gid):
        return {"ok": True, "install": [{"name": "torch", "version": "2.15.0", "size": 200 * 1024 * 1024,
                                         "license": "BSD-3-Clause"}],
                "conflicts": [], "incompatible": [], "unknown_licenses": [], "total_size": 200 * 1024 * 1024,
                "unknown_sizes": 0, "error": ""}

    def install(self, gid, consent=False):
        self.calls.append((gid, consent))
        self.installed = True
        return {"ok": True, "installed": [], "rolled_back": False}


def test_install_after_consent_shows_size_and_licenses(main_window, monkeypatch, qtbot, dialogs):
    fake = FakeDeps()
    monkeypatch.setattr(main_window, "deps", fake)
    seen = {}

    def confirm(parent, group, plan):
        seen["text"] = (group["title"], plan["total_size"], plan["install"][0]["license"])
        return True
    monkeypatch.setattr(deps_ui, "confirm_install", confirm)
    dlg = main_window.show_deps()
    assert dlg.table.rowCount() == 2 and dlg.table.item(1, 2).text().startswith("не хватает")
    dlg.table.selectRow(1)
    dlg.install()
    qtbot.waitUntil(lambda: bool(fake.calls), timeout=10000)
    assert fake.calls == [("ace-learning", True)]
    assert seen["text"] == ("Обучение", 200 * 1024 * 1024, "BSD-3-Clause")
    qtbot.waitUntil(lambda: dlg.table.item(1, 2).text() == "установлено", timeout=10000)
    dlg.close()


def test_startup_check_without_missing_groups_asks_nothing(main_window, monkeypatch, dialogs):
    monkeypatch.setattr(main_window, "deps", FakeDeps())
    assert main_window._check_dependencies() == []
