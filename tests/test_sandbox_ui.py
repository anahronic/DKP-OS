# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель «Песочницы» (2N, S-25 §5.6): возможности компьютера, среды, остановка, журнал."""
import sys
import threading

from dkpreadeditor.core import sandbox as S
from dkpreadeditor.core.processes import ProcessRegistry


def rows(table):
    return [[table.item(r, c).text() if table.item(r, c) else "" for c in range(table.columnCount())]
            for r in range(table.rowCount())]


def test_panel_shows_capabilities_sessions_and_stops(main_window, tmp_path, monkeypatch, qtbot):
    mgr = S.SandboxManager(tmp_path / "sbx", registry=ProcessRegistry(),
                           backends=[S.TrustedNativeBackend(), S.UnavailableBackend("x-vm", S.VM, "нет виртуализации")])
    monkeypatch.setattr(main_window.core, "sandbox", mgr)
    dlg = main_window.show_sandbox()
    qtbot.waitUntil(lambda: dlg.btn_refresh.isEnabled() and dlg.caps.rowCount() == 2, timeout=20000)
    caps = rows(dlg.caps)
    assert caps[0][1] == "native" and caps[0][2] == "да" and "чистое окружение" in caps[0][3]
    assert caps[1][1] == "x-vm" and caps[1][2] == "нет" and caps[1][3] == "нет виртуализации"

    out = {}
    prof = S.Profile("p", S.TRUSTED, runtime=S.python_runtime())
    t = threading.Thread(target=lambda: out.setdefault("r", mgr.run(
        prof, [sys.executable, "-I", "-c", "import time;time.sleep(60)"], owner="ace", title="эксперимент")))
    t.start()
    qtbot.waitUntil(lambda: any("выполняется" in r[3] for r in rows(dlg.sessions)), timeout=20000)
    r = rows(dlg.sessions)[0]
    assert r[1] == "ace — эксперимент" and "доверенный процесс" in r[2] and "время, с" in r[5]
    dlg.sessions.selectRow(0)
    assert "Гарантии" in dlg.log.toPlainText()
    assert dlg.btn_stop.isEnabled()
    dlg.stop_selected()
    t.join(15)
    assert out["r"].status == "cancelled"
    qtbot.waitUntil(lambda: "остановлено" in rows(dlg.sessions)[0][3], timeout=10000)

    refused = mgr.run(S.Profile("p", S.VM), ["x"], owner="court")
    assert refused.status == "refused"
    qtbot.waitUntil(lambda: any("отказ" in x[3] for x in rows(dlg.sessions)), timeout=10000)
    i = next(k for k, x in enumerate(rows(dlg.sessions)) if "отказ" in x[3])
    dlg.sessions.selectRow(i)
    assert "понижение уровня запрещено" in dlg.log.toPlainText()
    dlg.close()
    assert dlg._listener not in mgr.listeners
