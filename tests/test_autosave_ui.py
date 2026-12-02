# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Интеллектуальное автосохранение в окне программы (S-15) — на управляемом виртуальном времени."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtWidgets import QMessageBox

from dkpreadeditor.core.autosave import AutoSavePolicy
from dkpreadeditor.shell import autosave_ui
from test_kl002_kl003 import STRUCTURED, _omml_docx

ROOT = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock(main_window):
    c = Clock()
    main_window.autosaver.manager.clock = c
    return c


def at(mw, clock, seconds):
    clock.t = float(seconds)
    mw._autosave_tick()


def counter(mw):
    lab = mw.autosaver.label
    return None if lab.isHidden() else (lab.text(), "e53935" in lab.styleSheet())


def open_text(mw, tmp_path, name="doc.txt", text="первая строка\n"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p, mw.open_path(str(p))


def test_counter_appears_turns_red_and_autosaves(main_window, clock, tmp_path):
    p, tab = open_text(main_window, tmp_path)
    at(main_window, clock, 0)
    assert counter(main_window) is None                         # открытие не запускает счётчик
    tab.editor.textCursor().insertText("правка ")
    at(main_window, clock, 119)
    tab.editor.textCursor().insertText("ещё ")                  # новые правки не сбрасывают срок
    at(main_window, clock, 119.5)
    assert counter(main_window) is None
    at(main_window, clock, 120)
    assert counter(main_window) == ("Без сохранения: 02:00", False)   # жёлтый
    at(main_window, clock, 240)
    assert counter(main_window) == ("Без сохранения: 04:00", True)    # красный
    assert "правка" not in p.read_text(encoding="utf-8")
    at(main_window, clock, 300)
    assert "правка ещё" in p.read_text(encoding="utf-8")        # автосохранение через 5 минут
    assert not tab.modified and counter(main_window) is None


def test_no_rewrite_without_changes(main_window, clock, tmp_path, monkeypatch):
    p, tab = open_text(main_window, tmp_path)
    writes = []
    orig = tab._write
    monkeypatch.setattr(tab, "_write", lambda path, notify=True: writes.append(path) or orig(path, notify))
    at(main_window, clock, 10_000)
    assert writes == []                                          # нет изменений — нет записи
    tab.editor.textCursor().insertText("x")
    at(main_window, clock, 10_100)
    at(main_window, clock, 10_400)
    assert len(writes) == 1
    at(main_window, clock, 20_000)
    assert len(writes) == 1


def test_manual_save_resets_immediately(main_window, clock, tmp_path):
    p, tab = open_text(main_window, tmp_path)
    tab.editor.textCursor().insertText("x")
    at(main_window, clock, 150)
    assert counter(main_window) is not None
    assert main_window.save()
    assert counter(main_window) is None                          # сразу, без ожидания таймера
    tab.editor.textCursor().insertText("y")                     # следующий цикл — с нуля
    at(main_window, clock, 250)
    assert counter(main_window) is None                          # прошло 100 с от новой правки
    at(main_window, clock, 150 + 120)
    assert counter(main_window) == ("Без сохранения: 02:00", False)


def test_undo_to_saved_state_hides_counter(main_window, clock, tmp_path):
    p, tab = open_text(main_window, tmp_path)
    tab.editor.textCursor().insertText("x")
    at(main_window, clock, 130)
    assert counter(main_window) is not None
    tab.editor.undo()
    assert not tab.modified and counter(main_window) is None


@pytest.mark.allow_errors
def test_failed_manual_save_keeps_counter(main_window, clock, tmp_path, monkeypatch, dialogs):
    from dkpreadeditor import officeio
    p, tab = open_text(main_window, tmp_path)
    tab.editor.textCursor().insertText("x")
    at(main_window, clock, 130)
    monkeypatch.setattr(officeio, "write_text", lambda *a, **k: (_ for _ in ()).throw(OSError("нет доступа")))
    assert not main_window.save()
    assert dialogs.errors()                                      # пользователь уведомлён
    at(main_window, clock, 131)
    assert counter(main_window) == ("Без сохранения: 02:11", False)


def test_autosave_failure_notifies_and_retries(main_window, clock, tmp_path, monkeypatch, dialogs):
    p, tab = open_text(main_window, tmp_path)
    tab.editor.textCursor().insertText("x")
    at(main_window, clock, 0)
    calls = []

    def broken(path, notify=True):
        calls.append(notify)
        tab.last_write_error = "диск заполнен"
        return False

    monkeypatch.setattr(tab, "_write", broken)
    at(main_window, clock, 300)
    assert calls == [False]                                      # без модального окна
    assert "диск заполнен" in main_window.status.currentMessage()
    assert counter(main_window)[1] and "диск заполнен" in main_window.autosaver.label.toolTip()
    at(main_window, clock, 330)
    assert calls == [False]
    at(main_window, clock, 360)
    assert calls == [False, False]                               # повтор через минуту
    assert not dialogs.errors()


def test_tabs_are_tracked_independently(main_window, clock, tmp_path):
    pa, a = open_text(main_window, tmp_path, "a.txt")
    pb, b = open_text(main_window, tmp_path, "b.txt")
    at(main_window, clock, 0)
    a.editor.textCursor().insertText("A")
    at(main_window, clock, 200)
    b.editor.textCursor().insertText("B")
    at(main_window, clock, 300)
    assert "A" in pa.read_text(encoding="utf-8") and "B" not in pb.read_text(encoding="utf-8")
    assert counter(main_window) is None                          # текущая вкладка b: прошло 100 с
    at(main_window, clock, 500)
    assert "B" in pb.read_text(encoding="utf-8")


def test_untitled_document_gets_recovery_draft_without_dialog(main_window, clock, dialogs):
    tab = main_window.new_text_doc(rich=False)
    at(main_window, clock, 0)
    tab.editor.textCursor().insertText("черновик без имени")
    at(main_window, clock, 300)                                  # диалог «Сохранить как» не открывается
    assert not any(c[0] == "save_dialog" for c in dialogs.calls)
    st = main_window.autosaver.store
    drafts = [json.loads((st.dir / f"{d}.json").read_text(encoding="utf-8")) for d in st.drafts_of_session()]
    assert [d["content"] for d in drafts] == ["черновик без имени"]
    assert tab.modified and counter(main_window)[1]
    assert "имени" in main_window.autosaver.label.toolTip()


def test_formula_document_is_drafted_not_overwritten(main_window, clock, tmp_path):
    path = _omml_docx(tmp_path / "f.docx", STRUCTURED[:1])
    original = open(path, "rb").read()
    tab = main_window.open_path(path)
    at(main_window, clock, 0)
    tab.editor.textCursor().insertText("правка ")
    at(main_window, clock, 300)
    assert open(path, "rb").read() == original
    assert len(main_window.autosaver.store.drafts_of_session()) == 1
    assert "формулы" in main_window.autosaver.label.toolTip()


def test_draft_removed_after_save_and_on_normal_exit(main_window, clock, dialogs, tmp_path):
    tab = main_window.new_text_doc(rich=False)
    at(main_window, clock, 0)
    tab.editor.textCursor().insertText("текст")
    at(main_window, clock, 300)
    st = main_window.autosaver.store
    assert st.drafts_of_session()
    dialogs.save_path = str(tmp_path / "saved.txt")
    assert main_window.save_as()
    at(main_window, clock, 301)
    assert st.drafts_of_session() == []
    main_window.autosaver.shutdown()
    assert not st.dir.exists()


def test_close_still_asks_about_unsaved_changes(main_window, clock, tmp_path, dialogs):
    p, tab = open_text(main_window, tmp_path)
    tab.editor.textCursor().insertText("x")
    dialogs.answer = QMessageBox.Cancel
    assert main_window.close_tab(main_window.tabs.indexOf(tab)) is False
    assert any("Сохранить изменения" in c[1] for c in dialogs.calls if c[0] == "question")


def test_settings_interval_and_counter(main_window, clock, tmp_path):
    from dkpreadeditor.utils import settings
    s = settings()
    try:
        s.setValue("autosave/interval_min", 1)
        s.setValue("autosave/show_after_min", 0)
        main_window.apply_autosave_settings()
        assert main_window.autosaver.manager.policy == AutoSavePolicy.from_minutes(interval_min=1, show_after_min=0)
        p, tab = open_text(main_window, tmp_path)
        at(main_window, clock, 0)
        tab.editor.textCursor().insertText("x")
        at(main_window, clock, 1)
        assert counter(main_window) == ("Без сохранения: 00:01", False)
        at(main_window, clock, 60)
        assert "x" in p.read_text(encoding="utf-8")
        s.setValue("autosave/enabled", False)
        main_window.apply_autosave_settings()
        tab.editor.textCursor().insertText("y")
        at(main_window, clock, 1000)
        assert "y" not in p.read_text(encoding="utf-8") and "выкл" in main_window.autosave_label.text()
    finally:
        for k in ("autosave/interval_min", "autosave/show_after_min", "autosave/enabled"):
            s.remove(k)
        main_window.apply_autosave_settings()


def test_recovery_after_crash(main_window, tmp_path):
    """Аварийный выход моделируется настоящим процессом, который держит блокировку сеанса и
    завершается без её снятия."""
    root = main_window.autosaver.store.root
    code = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "from PySide6.QtCore import QLockFile\n"
        "from dkpreadeditor.core.recovery import RecoveryStore\n"
        "st = RecoveryStore(Path(sys.argv[1]), 's-crashed'); st.open()\n"
        "lock = QLockFile(str(st.dir / 'session.lock')); assert lock.tryLock(0)\n"
        "st.write('d1', {'studio': 'text', 'rich': False, 'title': 'Заметка', 'path': None, 'format': 'text'},"
        " 'текст до сбоя')\n"
        "os._exit(3)\n")
    r = subprocess.run([sys.executable, "-c", code, str(root)], cwd=ROOT, capture_output=True, text=True,
                       env=dict(os.environ, PYTHONPATH=str(ROOT)), timeout=60)
    assert r.returncode == 3, r.stderr
    assert (root / "s-crashed" / "session.lock").exists()
    # живой сеанс (этот процесс) не считается аварийным
    assert autosave_ui._session_alive(main_window.autosaver.store.dir)
    assert not autosave_ui._session_alive(root / "s-crashed")
    opened = main_window.autosaver.restore_orphans(ask=False)
    assert len(opened) == 1 and opened[0].editor.toPlainText() == "текст до сбоя"
    assert opened[0].modified and "аварийного" in opened[0].banner.text()
    assert not (root / "s-crashed").exists()
