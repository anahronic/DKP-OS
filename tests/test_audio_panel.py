# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель DKP Audio Studio в DKP OS (DKP-DEV-011-R1, этап G): настоящий модуль в песочнице isolated, панель
DKP OS вызывает только команды ``as.*``. Сквозной сценарий через интерфейс: новый проект, дорожка, импорт файла
(DKP OS копирует выбранный файл в папку студии; 44,1 кГц переводится в частоту проекта), громкость в микшере, клип в
слот Live и запуск (ячейка подсвечивается), живой измеритель громкости мастера, экспорт с нормализацией,
анализ для реставрации, отмена. Звук — испытательное устройство fakeA (без прав на звуковую карту)."""
import json
import os

import numpy as np
import pytest

from tests.test_audio_studio import MID, _need_isolated


@pytest.fixture
def panel(main_window, qtbot, monkeypatch):
    w = main_window
    _need_isolated(w)
    w.modules.discover()
    w.modules.enable(MID, [])
    info = w.modules.activate(MID)
    assert info["state"] == "active", info
    dock = w.open_module_ui(MID)
    assert dock is not None
    from dkpreadeditor.shell.audio_panel import AudioPanel
    p = dock.widget()
    assert isinstance(p, AudioPanel) and p.state_dir
    w.show()
    dock.show()
    qtbot.waitExposed(w)
    assert p.isVisible()                               # the panel polls the studio only while visible
    yield w, p
    try:
        from dkpreadeditor.core.commands import REGISTRY
        REGISTRY.execute("as.transport.stop")
    except Exception:                                  # noqa: BLE001
        pass
    if MID in w.modules._handles:
        w.modules.deactivate(MID)
    w.modules.disable(MID)


def _wait(qtbot, p, cond, timeout=20000):
    """Ожидание с текстом строки состояния панели в сообщении об ошибке."""
    try:
        qtbot.waitUntil(cond, timeout=timeout)
    except Exception as e:                             # noqa: BLE001
        raise AssertionError(f"{e}; panel status: {p.status.text()!r}") from None


def test_audio_studio_panel_end_to_end(panel, qtbot, monkeypatch, tmp_path):
    import soundfile as sf
    from PySide6.QtWidgets import QInputDialog
    w, p = panel
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("Panel test", True)))
    p.new_project()
    _wait(qtbot, p, lambda: p.project is not None and p.project.get("name") == "Panel test", timeout=20000)
    p.call("as.track.add", {"kind": "audio"}, lambda r: p.refresh_state())
    _wait(qtbot, p, lambda: any(t["kind"] == "audio" for t in p.project["tracks"]), timeout=20000)
    tid = next(t["id"] for t in p.project["tracks"] if t["kind"] == "audio")
    src = str(tmp_path / "tone44k.wav")
    t = np.arange(44100 * 2) / 44100.0
    sf.write(src, np.stack([0.3 * np.sin(2 * np.pi * 440 * t)] * 2, axis=1), 44100, subtype="PCM_24")
    p.import_file(src, tid)
    _wait(qtbot, p, lambda: len(p.project.get("clips", [])) == 1, timeout=30000)
    clip = p.project["clips"][0]
    assert abs(clip["length_s"] - 2.0) < 0.01 and p.project["sample_rate"] == 48000     # converted to 48 kHz
    # mixer: the gain spin box of the track sends as.track.set
    spin = p.mixer.cellWidget(0, 2)
    spin.setValue(-6.0)
    spin.editingFinished.emit()
    _wait(qtbot, p, lambda: next(x for x in p.project["tracks"] if x["id"] == tid)["gain_db"] == -6.0, timeout=20000)
    assert not p.status.text().startswith("Ошибка"), p.status.text()
    # Live: the clip into scene 1 of the track, launch it, the cell turns green
    p.tabs.setCurrentIndex(2)
    p.clip_for_slot.setCurrentIndex(p.clip_for_slot.findData(clip["id"]))
    p.grid.setCurrentCell(0, 0)
    p.put_clip()
    _wait(qtbot, p, lambda: len(p.project.get("slots", [])) == 1, timeout=20000)
    p.quant.setCurrentText("1/4")
    p.call("as.live.quantization", {"value": "1/4"}, lambda r: p.refresh_state())
    _wait(qtbot, p, lambda: p.project["launch_quantization"] == "1/4", timeout=20000)
    p.launch_cell(0, 0)
    _wait(qtbot, p, lambda: p.grid.item(0, 0) is not None and
                    p.grid.item(0, 0).background().color().name() == "#7ccf7c", timeout=20000)
    # the master's EBU Mode meter shows a momentary loudness
    _wait(qtbot, p, lambda: p.loud["momentary"].text().endswith("LUFS"), timeout=20000)
    p.call("as.live.stop_all", {"quantization": "none"})
    p.call("as.transport.stop", {})
    # export with options: FLAC 24, normalised to -20 LUFS
    p.tabs.setCurrentIndex(3)
    p.ex_name.setText("mix.flac")
    p.ex_format.setCurrentText("FLAC")
    p.ex_norm.setChecked(True)
    p.ex_target.setValue(-20.0)
    p.export()
    _wait(qtbot, p, lambda: '"loudness"' in p.ex_report.toPlainText(), timeout=60000)
    rep = json.loads(p.ex_report.toPlainText())
    assert rep["path"].endswith("mix.flac") and os.path.isfile(rep["path"])
    assert abs(rep["loudness"]["integrated_lufs"] + 20.0) < 0.2
    # MIDI export of a project without MIDI clips: a typed refusal shown in the status line (not a failure)
    p.export_midi()
    _wait(qtbot, p, lambda: p.status.text().startswith("Ошибка") and "MIDI" in p.status.text(), timeout=20000)
    # restoration: analysis of the imported clip
    p.tabs.setCurrentIndex(4)
    p.rs_clip.setCurrentIndex(p.rs_clip.findData(clip["id"]))
    p.call("as.restore.analyze", {"clip_id": clip["id"]}, lambda r: p.rs_report.setPlainText(json.dumps(r)))
    _wait(qtbot, p, lambda: '"report"' in p.rs_report.toPlainText(), timeout=30000)
    # undo, step by step: first the launch quantization change, then the slot assignment
    assert p.project["launch_quantization"] == "1/4"
    p.call("as.edit.undo", {}, lambda r: p.refresh_state())
    _wait(qtbot, p, lambda: p.project["launch_quantization"] != "1/4", timeout=20000)
    assert len(p.project["slots"]) == 1
    p.call("as.edit.undo", {}, lambda r: p.refresh_state())
    _wait(qtbot, p, lambda: len(p.project.get("slots", [])) == 0, timeout=20000)


def test_every_studio_command_title_and_panel_string_is_translated():
    """Заголовки всех команд ``as.*`` (их видно в палитре команд, журнале, правах) и все строки панели студии
    переведены на английский и иврит (исходные строки — русские)."""
    import ast
    import re
    from dkpreadeditor import lang_en, lang_he
    from tests.test_audio_studio import ROOT
    src = open(os.path.join(ROOT, "modules", "dkp-as", "host_adapter", "worker.py"), encoding="utf-8").read()
    titles = re.findall(r'"title": "([^"]+)"', src)
    for cid, t in re.findall(r'cmd\("(as\.[a-z_.]+)", "([^"]+)"', src):
        titles.append(("Audio Studio Live: " if cid.startswith("as.live.") else "Audio Studio: ") + t)
    assert len(titles) >= 50
    panel_src = open(os.path.join(ROOT, "dkpreadeditor", "shell", "audio_panel.py"), encoding="utf-8").read()
    panel = {n.args[0].value for n in ast.walk(ast.parse(panel_src))
             if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "_t" and n.args
             and isinstance(n.args[0], ast.Constant)}
    assert len(panel) >= 100
    for lang in (lang_en, lang_he):
        missing = [s for s in titles + sorted(panel) if s not in lang.STRINGS]
        assert missing == [], (lang.__name__, missing)
