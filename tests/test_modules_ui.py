# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Окно «Подсистемы» и порт ui (S-25 §11, контракт 15): включение с одобрением прав, панель модуля в главном
окне, отключение убирает панель и команды."""
import json
import uuid

from PySide6.QtWidgets import QDockWidget

from dkpreadeditor.core.commands import REGISTRY
from dkpreadeditor.core.modules import ModuleManager
from dkpreadeditor.shell import modules_ui

CODE = '''
from PySide6.QtWidgets import QLabel
from dkpreadeditor.core.commands import Command


def activate(services):
    services.commands.register(Command("NS.ping", "Ping", lambda ctx, p: "pong", permissions={"read"}))
    return None


def widget(services, parent):
    return QLabel("NS panel " + services.ui.locale(), parent)
'''


def make(root, mid):
    ns, pkg = "m" + uuid.uuid4().hex[:8], "pkg_" + uuid.uuid4().hex[:10]
    d = root / mid
    (d / pkg).mkdir(parents=True)
    (d / pkg / "__init__.py").write_text("", encoding="utf-8")
    (d / pkg / "host.py").write_text(CODE.replace("NS", ns), encoding="utf-8")
    man = {"id": mid, "name": "Test subsystem", "version": "0.3.0", "license": "AGPL-3.0-or-later",
           "description": "тестовая подсистема",
           "requires": {"python": ">=3.12", "dkp_api": {"commands": ">=1.0,<2", "events": ">=1.1,<2",
                                                        "storage": ">=1.0,<2"}},
           "optional": {"ui": ">=1.0,<2"}, "entry": f"{pkg}.host:activate", "entry_widget": f"{pkg}.host:widget",
           "namespaces": {"commands": ns, "events": ns, "data": ns}, "permissions": ["command.read"],
           "isolation": "in-process-ui", "default_enabled": False}
    (d / "dkp-plugin.json").write_text(json.dumps(man), encoding="utf-8")
    return ns


def test_modules_dialog_enable_open_disable(main_window, tmp_path, monkeypatch, dialogs):
    bundled = tmp_path / "modules"
    ns = make(bundled, "test-sub")
    mm = ModuleManager(tmp_path / "mm", bundled_root=bundled, services_factory=main_window._module_services,
                       audit=main_window.core.audit)
    monkeypatch.setattr(main_window, "modules", mm)
    dlg = main_window.show_modules()
    assert dlg.table.rowCount() == 1 and dlg.table.item(0, 3).text() == "проверен, выключен"
    dlg.table.selectRow(0)
    assert "command.read" in dlg.details.toPlainText()
    seen = {}
    monkeypatch.setattr(modules_ui, "ask_permissions", lambda parent, info: seen.setdefault("p", info["permissions"]))
    dlg.enable()
    assert seen["p"] == ["command.read"]
    assert dlg.table.item(0, 3).text() == "работает" and REGISTRY.get(f"{ns}.ping") is not None
    dock = dlg.open_module()
    assert isinstance(dock, QDockWidget) and dock.objectName() == "test-sub.main"
    assert dock.widget().text().startswith(f"{ns} panel")
    assert main_window.findChild(QDockWidget, "test-sub.main") is not None
    dlg.disable()
    assert dlg.table.item(0, 3).text() == "выключен"
    assert REGISTRY.get(f"{ns}.ping") is None
    assert main_window.findChild(QDockWidget, "test-sub.main") is None or not dock.isVisible()
    dlg.close()
