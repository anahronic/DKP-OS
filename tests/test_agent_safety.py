# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Безопасность агентной среды (решение координатора, раздел 2) и Codex через App Server с
разрешениями по шагам. Настоящие CLI не вызываются: поддельные ``fake_claude.py`` и
``fake_codex_app.py`` повторяют их протоколы (реальные проверки — tests/integration)."""
import sys
import types
from pathlib import Path

import pytest
from PySide6.QtWidgets import QLabel, QMessageBox, QPlainTextEdit
from pytestqt.exceptions import TimeoutError as QtTimeoutError

from dkpreadeditor.agents import claude, codex_app

FAKE = Path(__file__).with_name("fake_claude.py")
FAKE_CODEX_APP = Path(__file__).with_name("fake_codex_app.py")


def panel_state(panel):
    """Что произошло с ходом агента — для сообщения об ошибке, если ожидание истекло
    (единичный сбой на Linux CI, b172fa7: карточка не появилась за 30 с, причина не видна)."""
    records = [{k: r.get(k) for k in ("kind", "tool", "decision", "risk", "reason") if r.get(k) is not None}
               for r in panel.journal.read()[-12:]]
    return (f"run={'нет' if panel.run is None else ('идёт' if panel.running else 'завершён')} mode={panel.mode} "
            f"cwd={panel.cwd()}\nжурнал агента: {records}\nпанель: {panel.log_text()[-2000:]}")


def wait_for(qtbot, panel, condition, what):
    try:
        qtbot.waitUntil(condition, timeout=30000)
    except QtTimeoutError:
        pytest.fail(f"за 30 с не дождались: {what}\n{panel_state(panel)}")


def wait_done(qtbot, panel):
    wait_for(qtbot, panel, lambda: panel.run is None, "завершения хода агента")


def first_card(qtbot, panel):
    wait_for(qtbot, panel, lambda: bool(panel.cards), "карточки подтверждения")
    return next(iter(panel.cards.values()))


def card_text(card):
    return " ".join(lbl.text() for lbl in card.findChildren(QLabel))


@pytest.fixture
def panel(main_window, tmp_path):
    def command(exe, opts, approval):
        argv, stdin = claude.command(exe, opts, approval)
        return [sys.executable, str(FAKE), *argv[1:]], stdin

    prov = types.SimpleNamespace(ID="claude", NAME="Claude Code", MODES=claude.MODES, MODELS=claude.MODELS,
                                 FILE_TOOLS=claude.FILE_TOOLS, find_executable=lambda: sys.executable,
                                 version=lambda exe=None: "fake 1.0", command=command, parse=claude.parse,
                                 describe_tool=claude.describe_tool)
    w = main_window
    w.code.open_folder(str(tmp_path))
    p = w.agents.panel
    p.provider = prov
    w.agents.toggle(True)
    yield p
    w.code.close_folder()


@pytest.fixture
def codex_panel(main_window, tmp_path):
    def create_run(exe, opts, parent=None):
        return codex_app.CodexAppRun(exe, opts, parent=parent, argv=[sys.executable, str(FAKE_CODEX_APP)])

    prov = types.SimpleNamespace(ID="codex", NAME="Codex", SERVER=True, APPROVALS=True, MODES=codex_app.MODES,
                                 MODELS=codex_app.MODELS, FILE_TOOLS=codex_app.FILE_TOOLS,
                                 find_executable=lambda: sys.executable, version=lambda exe=None: "codex fake",
                                 describe_tool=codex_app.describe_tool, create_run=create_run)
    w = main_window
    w.code.open_folder(str(tmp_path))
    p = w.agents.panel
    p.set_provider("codex")
    p.mode_combo.setCurrentIndex(p.mode_combo.findData("ask"))   # настройки профиля общие для тестов
    p.provider = prov
    w.agents.toggle(True)
    yield p
    p.set_provider("claude")
    w.code.close_folder()


# ---------------------------------------------------------------------- Codex App Server
def test_codex_app_file_change_needs_approval(codex_panel, qtbot, tmp_path):
    p = codex_panel
    assert p.mode == "ask"
    assert p.send("write made.txt by codex app")
    card = first_card(qtbot, p)
    assert card.req.tool_name == "Patch" and "+by codex app" in card.detail.toPlainText()
    assert not (tmp_path / "made.txt").exists()       # до решения пользователя файла нет
    card.allow_btn.click()
    wait_done(qtbot, p)
    assert (tmp_path / "made.txt").read_text(encoding="utf-8") == "by codex app"
    assert "токенов: 777" in p.status.text()
    assert any(f.endswith("made.txt") for f in p.tracker.files())


def test_codex_app_decline_and_command(codex_panel, qtbot, tmp_path):
    p = codex_panel
    assert p.send("write no.txt nope")
    first_card(qtbot, p).deny_btn.click()
    wait_done(qtbot, p)
    assert not (tmp_path / "no.txt").exists() and "Действие отклонено" in p.log_text()
    assert p.send("run pytest -q")
    card = first_card(qtbot, p)
    assert card.req.tool_name == "Bash" and "pytest -q" in card.detail.toPlainText()
    card.allow_btn.click()
    wait_done(qtbot, p)
    assert "Команда: pytest -q" in p.log_text()


def test_codex_app_session_rule_uses_accept_for_session(codex_panel, qtbot, tmp_path):
    p = codex_panel
    assert p.send("write s.txt session")
    card = first_card(qtbot, p)
    decisions = []
    orig = card.req._decide
    card.req._decide = lambda d: decisions.append(d) or orig(d)
    card.always_btn.click()
    wait_done(qtbot, p)
    assert decisions == ["acceptForSession"] and ("edit",) in p.rules


def test_codex_app_stop_and_resume(codex_panel, qtbot):
    p = codex_panel
    assert p.send("slow")
    qtbot.waitUntil(lambda: "working slowly" in p.log_text(), timeout=30000)
    sid = p.session_id
    assert sid and p.stop()
    wait_done(qtbot, p)
    assert p.send("after")
    wait_done(qtbot, p)
    assert f"echo: after thread={sid}" in p.log_text()   # thread/resume продолжает тот же поток


# ---------------------------------------------------------------------- журнал и откат
def test_journal_records_run_and_decisions(panel, qtbot):
    assert panel.send("write j.txt journal")
    first_card(qtbot, panel).allow_btn.click()
    wait_done(qtbot, panel)
    records = panel.journal.read()
    kinds = [r["kind"] for r in records]
    for k in ("run_start", "approval_request", "approval", "tool", "run_end"):
        assert k in kinds, kinds
    end = [r for r in records if r["kind"] == "run_end"][-1]
    assert end["files_changed"] == ["j.txt"] and end["ok"]
    dlg = panel.studio.show_journal()
    assert "run_start" in dlg.findChild(QPlainTextEdit).toPlainText()
    dlg.close()


def test_rollback_last_turn_without_git(panel, qtbot, tmp_path, dialogs):
    f = tmp_path / "doc.txt"
    f.write_bytes(b"original")
    assert panel.send("hello")       # первый ход: снимок начала разговора
    wait_done(qtbot, panel)
    assert panel.send("write doc.txt changed by agent")
    first_card(qtbot, panel).allow_btn.click()
    wait_done(qtbot, panel)
    assert f.read_bytes() == b"changed by agent"
    dlg = panel.show_changes()
    assert dlg.undo_turn_btn.isEnabled() and dlg.undo_all_btn.isEnabled()
    dialogs.answer = QMessageBox.Yes
    assert dlg._undo_turn() == ["doc.txt"]
    assert f.read_bytes() == b"original"
    dlg.close()
    assert any(r["kind"] == "rollback" for r in panel.journal.read())


# ---------------------------------------------------------------------- опасные действия
def test_dangerous_command_always_needs_explicit_approval(panel, qtbot):
    panel.rules.add(("cmd", "git push --force origin main"))   # даже если правило уже есть
    assert panel.send("bash git push --force origin main")
    card = first_card(qtbot, panel)
    assert card.risk.dangerous and card.always_btn.isHidden()
    assert "принудительно" in card_text(card)
    card.deny_btn.click()
    wait_done(qtbot, panel)
    assert "Отклонено действий: 1" in panel.log_text()


def test_safe_command_rule_still_auto_approves(panel, qtbot):
    panel.rules.add(("cmd", "pytest -q"))
    assert panel.send("bash pytest -q")
    wait_done(qtbot, panel)
    assert not panel.cards and "Отклонено" not in panel.log_text()


def test_unsaved_editor_changes_block_auto_approval(panel, qtbot, tmp_path, main_window):
    f = tmp_path / "open.txt"
    f.write_bytes(b"disk")
    tab = main_window.open_path(str(f))
    tab.editor.insertPlainText("user typing ")
    panel.rules.add(("edit",))
    assert panel.send("write open.txt agent")
    card = first_card(qtbot, panel)
    assert "несохранённые правки" in card_text(card)
    card.deny_btn.click()
    wait_done(qtbot, panel)
    assert f.read_bytes() == b"disk" and tab.modified


def test_outside_workspace_edit_is_flagged(panel, qtbot, tmp_path):
    outside = tmp_path.parent / (tmp_path.name + "-outside.txt")
    assert panel.send(f"write ..{chr(47)}{outside.name} escaped")
    card = first_card(qtbot, panel)
    assert card.risk.outside and card.always_btn.isHidden() and "вне папки проекта" in card_text(card)
    card.deny_btn.click()
    wait_done(qtbot, panel)
    assert not outside.exists()


def test_warns_about_other_agent_in_same_folder(panel, qtbot, main_window, tmp_path):
    v = main_window.terminal.run_program([sys.executable, "-c", "import time; time.sleep(30)"], cwd=str(tmp_path),
                                         title="Claude Code")
    qtbot.waitUntil(lambda: v.running, timeout=10000)
    assert panel.send("hello")
    wait_done(qtbot, panel)
    assert "В этой же папке в терминале работает: Claude Code" in panel.log_text()
