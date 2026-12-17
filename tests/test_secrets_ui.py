# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Окно «Секреты DKP OS» (2I): ключи без значений, добавление, ротация, отзыв, удаление; недоступное
системное хранилище — сообщение и отключённые действия."""
import pytest

from dkpreadeditor.core import redaction
from dkpreadeditor.core.commands import REGISTRY
from dkpreadeditor.core.secrets import Backend, MemoryBackend, SecretStore
from dkpreadeditor.shell import secrets_ui


@pytest.fixture
def mem_store(main_window, tmp_path, monkeypatch):
    s = SecretStore(tmp_path / "data" / "secrets", backend=MemoryBackend(), audit=main_window.core.audit)
    monkeypatch.setattr(main_window.core, "secrets", s)
    yield s
    redaction.forget_secrets()


def table_rows(dlg):
    return [[dlg.table.item(r, c).text() for c in range(4)] for r in range(dlg.table.rowCount())]


def test_dialog_add_rotate_revoke_delete(main_window, mem_store, monkeypatch, dialogs):
    monkeypatch.setattr(secrets_ui, "ask_key", lambda parent: "github.token")
    values = iter(["first-secret-value", "second-secret-value"])
    monkeypatch.setattr(secrets_ui, "ask_value", lambda parent, title, label: next(values))
    REGISTRY.execute("secrets.manage")
    dlg = main_window._secrets_dlg
    dlg.add()
    rows = table_rows(dlg)
    assert rows[0][0] == "github.token" and rows[0][1] == "1" and rows[0][3] == "действует"
    assert all("first-secret-value" not in cell for row in rows for cell in row)   # значения не показываются
    dlg.table.selectRow(0)
    dlg.rotate()
    assert table_rows(dlg)[0][1] == "2" and mem_store.get("github.token") == "second-secret-value"
    dialogs.answer = __import__("PySide6.QtWidgets", fromlist=["QMessageBox"]).QMessageBox.Yes
    dlg.table.selectRow(0)
    dlg.revoke()
    assert table_rows(dlg)[0][3] == "отозван" and mem_store.get("github.token") is None
    dlg.table.selectRow(0)
    dlg.delete()
    assert dlg.table.rowCount() == 0
    dlg.close()


def test_dialog_when_os_store_is_unavailable(main_window, tmp_path, monkeypatch):
    s = SecretStore(tmp_path / "data" / "secrets", backend=Backend())
    monkeypatch.setattr(main_window.core, "secrets", s)
    dlg = main_window.show_secrets()
    assert "недоступно" in dlg.info.text() and not dlg.buttons["add"].isEnabled()
    dlg.close()


def test_real_store_is_configured_without_file_fallback(main_window):
    s = main_window.core.secrets
    assert s.backend.name != "memory (tests only)"
    assert "secrets" in str(s.dir)


def test_dialog_reports_unconfirmed_deletion_and_cleanup(main_window, tmp_path, monkeypatch, dialogs):
    """QA-002-002: окно не сообщает об успехе, если хранилище не удалило значение."""
    from PySide6.QtWidgets import QMessageBox

    class Stuck(MemoryBackend):
        broken = True

        def delete(self, target):
            return True if self.broken else super().delete(target)
    s = SecretStore(tmp_path / "data" / "secrets", backend=Stuck())
    monkeypatch.setattr(main_window.core, "secrets", s)
    s.set("github.token", "stuck-secret-value")
    dlg = main_window.show_secrets()
    dialogs.answer = QMessageBox.Yes
    dlg.table.selectRow(0)
    dlg.revoke()
    info = dialogs.kinds("information")[-1]
    assert "НЕ удалило" in info and "поставщик" in info
    assert "повторите" in table_rows(dlg)[0][3]
    s.backend.broken = False
    dlg.cleanup()
    assert table_rows(dlg)[0][3] == "отозван"
    assert "не от программ" in dlg.info.text()
    dlg.close()
    redaction.forget_secrets()


def test_dialog_reports_unknown_store_state(main_window, tmp_path, monkeypatch, dialogs):
    """QA-002-002-R1: при недоступном хранилище окно не сообщает ни об удалении, ни об отсутствии значения."""
    from PySide6.QtWidgets import QMessageBox

    class Flaky(MemoryBackend):
        down = False

        def lookup(self, target):
            return ("unknown", None, "down") if self.down else super().lookup(target)

        def delete(self, target):
            if self.down:
                raise OSError("down")
            return super().delete(target)
    s = SecretStore(tmp_path / "data" / "secrets", backend=Flaky())
    monkeypatch.setattr(main_window.core, "secrets", s)
    s.set("github.token", "flaky-secret-value")
    dlg = main_window.show_secrets()
    dialogs.answer = QMessageBox.Yes
    dlg.table.selectRow(0)
    s.backend.down = True
    dlg.revoke()
    info = dialogs.kinds("information")[-1]
    assert "неизвестно" in info and "НЕ подтверждено" in info and "удалено из системного" not in info
    assert "неизвестно" in table_rows(dlg)[0][3]
    s.backend.down = False
    dlg.cleanup()
    assert table_rows(dlg)[0][3] == "отозван"
    dlg.close()
    redaction.forget_secrets()
