# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Резервная копия данных DKP OS и восстановление из меню «Инструменты» (S-25 §14, D-086, CT-STO-005)."""
import types

from PySide6.QtWidgets import QFileDialog, QMessageBox

from dkpreadeditor.core.storage import StorageService
from dkpreadeditor.shell import backup_ui


def test_backup_and_restore_from_tools_menu(main_window, tmp_path, monkeypatch, qtbot, dialogs):
    st = StorageService(tmp_path / "data")
    monkeypatch.setattr(main_window.core, "storage", st)
    st.scoped("court").write_atomic("cases/a.json", b'{"case": 1}')
    titles = [a.text() for a in (main_window.act_backup, main_window.act_restore)]
    assert titles == ["Резервная копия данных…", "Восстановить данные из копии…"]

    dest = tmp_path / "copy.zip"
    dialogs.save_path = str(dest)
    main_window.act_backup.trigger()
    qtbot.waitUntil(lambda: any("Резервная копия данных создана" in t for t in dialogs.kinds("information")),
                    timeout=20000)
    assert dest.is_file()
    note = next(t for t in dialogs.kinds("information") if "Резервная копия данных создана" in t)
    assert "Секреты" in note and "в копию не входят" in note          # ограничение сказано пользователю

    st.scoped("court").write_atomic("cases/a.json", b'{"case": 2}')
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(dest), ""))
    dialogs.answer = QMessageBox.Yes
    main_window.act_restore.trigger()
    qtbot.waitUntil(lambda: any("Восстановление подготовлено" in t for t in dialogs.kinds("information")),
                    timeout=20000)
    assert any("Права подсистем" in t for t in dialogs.kinds("question"))
    assert st.pending_restore() is not None
    assert (st.root / "court" / "cases" / "a.json").read_bytes() == b'{"case": 2}'   # до перезапуска не меняется

    main_window.act_restore.trigger()                       # повторный выбор — предложение отменить
    assert st.pending_restore() is None and "Подготовленное восстановление отменено." in dialogs.kinds("information")

    st.stage_restore(dest)
    monkeypatch.setattr(main_window.core, "restore", st.apply_pending_restore())   # «следующий запуск»
    text = backup_ui.report_restore(main_window)
    assert "Данные восстановлены из резервной копии: court" in text and main_window.core.restore is None
    assert (st.root / "court" / "cases" / "a.json").read_bytes() == b'{"case": 1}'


def test_backup_stops_active_subsystems_and_starts_them_again(main_window, tmp_path, qtbot, dialogs):
    calls = []

    class Modules:
        def list(self):
            return [{"id": "dkp-court", "state": "active"}, {"id": "dkp-ce", "state": "enabled"}]

        def deactivate(self, mid):
            calls.append(("deactivate", mid))

        def activate(self, mid):
            calls.append(("activate", mid))

    st = StorageService(tmp_path / "data")
    st.scoped("court").write_atomic("x.txt", b"1")

    def export(dest):
        calls.append(("export", dest))
        return StorageService.export_backup(st, dest)
    st.export_backup = export
    mw = types.SimpleNamespace(core=types.SimpleNamespace(storage=st), modules=Modules())
    done = []
    backup_ui.run_backup(mw, str(tmp_path / "b.zip"), on_finished=lambda s, r: done.append(s.state))
    qtbot.waitUntil(lambda: done == ["done"], timeout=20000)
    assert [c[0] for c in calls] == ["deactivate", "export", "activate"]     # копия — при остановленной подсистеме
    assert calls[0][1] == calls[2][1] == "dkp-court"


def test_rejected_copy_is_reported_and_nothing_is_prepared(main_window, tmp_path, qtbot, dialogs):
    st = StorageService(tmp_path / "data")
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    mw = types.SimpleNamespace(core=types.SimpleNamespace(storage=st))
    done = []
    backup_ui.run_stage_restore(mw, str(bad), on_finished=lambda s, r: done.append(s.state))
    qtbot.waitUntil(lambda: bool(done), timeout=20000)
    assert done != ["done"] and any("Копия не принята" in t for t in dialogs.kinds("warning"))
    assert st.pending_restore() is None
