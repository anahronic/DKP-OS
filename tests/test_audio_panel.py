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
from PySide6.QtCore import Qt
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


def test_audio_studio_panel_end_to_end(panel, qtbot, monkeypatch, tmp_path, dialogs):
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
    assert os.listdir(os.path.join(p.state_dir, "inbox")) == []          # audit R1-13: the handed-over copy is gone
    # mixer: the gain spin box of the track sends as.track.set
    spin = p.mixer.cellWidget(0, 2)
    spin.setValue(-6.0)
    spin.editingFinished.emit()
    _wait(qtbot, p, lambda: next(x for x in p.project["tracks"] if x["id"] == tid)["gain_db"] == -6.0, timeout=20000)
    assert not p.status.text().startswith("Ошибка"), p.status.text()
    # timeline: split the imported clip at 1.0 s in the clip list, then undo
    monkeypatch.setattr(QInputDialog, "getDouble", staticmethod(lambda *a, **k: (1.0, True)))
    p.clips.selectRow(0)
    p.split_clip()
    _wait(qtbot, p, lambda: len(p.project.get("clips", [])) == 2, timeout=20000)
    starts = sorted(c["start_s"] for c in p.project["clips"])
    assert starts == [0.0, 1.0] and abs(sum(c["length_s"] for c in p.project["clips"]) - 2.0) < 1e-3
    p.call("as.edit.undo", {}, lambda r: p.refresh_state())
    _wait(qtbot, p, lambda: len(p.project.get("clips", [])) == 1, timeout=20000)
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
    # the mixer shows the level of the playing track (post-fader peak / RMS, dBFS)
    p.tabs.setCurrentIndex(1)
    _wait(qtbot, p, lambda: p.mixer.item(0, 7) is not None and "/" in p.mixer.item(0, 7).text(), timeout=20000)
    peak = float(p.mixer.item(0, 7).text().split("/")[0])
    assert -40.0 < peak < 0.0, p.mixer.item(0, 7).text()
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
    dialogs.save_path = str(tmp_path / "copy.flac")                       # "save a copy" of the export
    p.copy_export()
    assert open(dialogs.save_path, "rb").read() == open(rep["path"], "rb").read(), p.status.text()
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
    # recording (AS3-13): arm the track in the mixer, record from the test device, stop — a take on the track
    p.tabs.setCurrentIndex(1)
    _wait(qtbot, p, lambda: p.mixer.cellWidget(0, 6) is not None, timeout=10000)
    p.mixer.cellWidget(0, 6).setChecked(True)
    _wait(qtbot, p, lambda: next(x for x in p.project["tracks"] if x["id"] == tid)["armed"], timeout=20000)
    clips_before = len(p.project["clips"])
    p.call("as.record.start", {}, lambda r: p.refresh_state())
    qtbot.wait(1500)
    p.call("as.record.stop", {}, lambda r: p.refresh_state())
    _wait(qtbot, p, lambda: len(p.project.get("clips", [])) == clips_before + 1, timeout=20000)
    take = [c for c in p.project["clips"] if c["track_id"] == tid][-1]
    assert take["length_s"] > 0.5
    rec_dir = os.path.join(p.state_dir, "Panel test.dkpas", "assets", "rec")     # the host's view of the folder
    wavs = [f for f in os.listdir(rec_dir) if f.endswith(".wav")]
    assert len(wavs) == 1
    z, zsr = sf.read(os.path.join(rec_dir, wavs[0]), always_2d=True)
    seg = z[zsr // 10: zsr // 10 + zsr // 2, 0]
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    assert abs(np.fft.rfftfreq(len(seg), 1 / zsr)[int(np.argmax(spec))] - 440.0) < 3.0   # the test device's tone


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


def test_midi_and_automation_are_edited_in_the_panel_and_heard_in_the_export(panel, qtbot, tmp_path):
    """AT-25 / AS-QA-003-11: an instrument track, notes written in the step grid (C4 for one beat in every bar),
    saved as a MIDI clip of the project and read back; a volume automation (-30 dB -> 0 dB over the first bar)
    entered as points; the export plays the note (261.6 Hz) and the ramp (the first beat quieter than the third);
    undo removes the automation."""
    import soundfile as sf
    w, p = panel
    p.call("as.project.new", {"name": "Grid test"}, lambda r: (p.refresh_projects(), p.refresh_state()))
    _wait(qtbot, p, lambda: p.project is not None and p.project.get("name") == "Grid test", timeout=20000)
    p.call("as.track.add", {"kind": "instrument", "name": "Keys"}, lambda r: p.refresh_state())
    _wait(qtbot, p, lambda: any(t["kind"] == "instrument" for t in p.project["tracks"]), timeout=20000)
    p.tabs.setCurrentIndex(6)
    _wait(qtbot, p, lambda: p.ed_track.count() == 1, timeout=10000)
    p.ed_bars.setValue(2)
    row = p.ROWS - 1 - (60 - p.ed_base.value())                     # C4
    for bar in range(2):
        for step in range(4):
            p._toggle_step(row, bar * 16 + step)
    assert p.grid_notes() == [[0, 960, 60, 100], [3840, 960, 60, 100]]
    p.save_midi_clip()
    _wait(qtbot, p, lambda: any(c["kind"] == "midi" for c in p.project.get("clips", [])), timeout=20000)
    _wait(qtbot, p, lambda: p.ed_clip.currentData() is not None, timeout=10000)
    p._grid_clear()
    assert p.grid_notes() == []
    p.load_midi_clip()
    _wait(qtbot, p, lambda: p.grid_notes() == [[0, 960, 60, 100], [3840, 960, 60, 100]], timeout=10000)
    # automation: volume of the instrument track, -30 dB at bar 1 rising to 0 dB at bar 2
    keys = next(t["id"] for t in p.project["tracks"] if t["kind"] == "instrument")
    p.au_track.setCurrentIndex(p.au_track.findData(keys))
    _wait(qtbot, p, lambda: p.au_param.findText("volume") >= 0, timeout=10000)
    p.au_param.setCurrentIndex(p.au_param.findText("volume"))
    p._add_point(1.0, -30.0)
    p._add_point(2.0, 0.0)
    assert p.automation_points() == [[0, -30.0, "linear"], [3840, 0.0, "linear"]]
    p.save_automation()
    _wait(qtbot, p, lambda: "volume" in p._lanes, timeout=20000)
    p.tabs.setCurrentIndex(3)
    p.ex_name.setText("grid.wav")
    p.ex_format.setCurrentText("WAV")
    p.ex_norm.setChecked(False)
    p.export()
    _wait(qtbot, p, lambda: '"grid.wav"' in p.ex_report.toPlainText() or "grid.wav" in p.ex_report.toPlainText(),
          timeout=60000)
    rep = json.loads(p.ex_report.toPlainText())
    y, sr = sf.read(rep["path"], always_2d=True)
    beat = sr // 2                                                  # 120 BPM
    first, bar2 = y[: beat // 2, 0], y[beat * 4: beat * 4 + beat // 2, 0]      # the note in bar 1 and in bar 2
    spec = np.abs(np.fft.rfft(bar2 * np.hanning(len(bar2))))
    f = np.fft.rfftfreq(len(bar2), 1 / sr)
    spec[(f < 100) | (f > 2000)] = 0.0
    assert abs(f[int(np.argmax(spec))] - 261.6) < 4.0                       # C4 is heard
    assert np.sqrt(np.mean(first ** 2)) < 0.5 * np.sqrt(np.mean(bar2 ** 2))   # the volume ramp from -30 dB
    # save, reopen from the project list: the notes and the automation come back from the files
    p.call("as.project.save", {}, lambda r: p.refresh_projects())
    _wait(qtbot, p, lambda: p.projects.findItems("Grid test.dkpas", Qt.MatchExactly) != [], timeout=20000)
    p.call("as.project.new", {"name": "Other"}, lambda r: p.refresh_state())
    _wait(qtbot, p, lambda: p.project.get("name") == "Other", timeout=20000)
    p.projects.setCurrentItem(p.projects.findItems("Grid test.dkpas", Qt.MatchExactly)[0])
    p.open_project()
    _wait(qtbot, p, lambda: p.project.get("name") == "Grid test", timeout=20000)
    p.tabs.setCurrentIndex(6)
    _wait(qtbot, p, lambda: p.ed_clip.count() == 2, timeout=10000)
    p.ed_clip.setCurrentIndex(1)
    p._grid_clear()
    p.load_midi_clip()
    _wait(qtbot, p, lambda: p.grid_notes() == [[0, 960, 60, 100], [3840, 960, 60, 100]], timeout=10000)
    p.au_track.setCurrentIndex(p.au_track.findData(keys))
    p.load_automation()
    _wait(qtbot, p, lambda: p._lanes.get("volume") == [[0, -30.0, "linear"], [3840, 0.0, "linear"]], timeout=10000)
    p.call("as.automation.set", {"track_id": keys, "param": "volume", "points": []},
           lambda r: (p.refresh_state(), p.load_automation()))
    _wait(qtbot, p, lambda: "volume" not in p._lanes, timeout=20000)
    p.call("as.edit.undo", {}, lambda r: (p.refresh_state(), p.load_automation()))      # undo brings it back
    _wait(qtbot, p, lambda: "volume" in p._lanes, timeout=20000)


def test_commands_keep_their_order_and_unsaved_changes_are_never_dropped(panel, qtbot, monkeypatch):
    """Found while testing R1 (data loss): panel commands were sent without a queue, so "Save" followed at once by
    "New project" could reach the studio in the opposite order — the new project was saved and the edits of the
    first were lost; and opening or creating a project dropped unsaved changes silently. Now the panel runs its
    commands strictly in order, asks about unsaved changes (save / discard / cancel), and the studio itself refuses
    to replace a project with unsaved changes unless the caller says to discard them."""
    import json as _json
    from PySide6.QtWidgets import QInputDialog, QMessageBox
    from dkpreadeditor.core.commands import REGISTRY, CommandError
    w, p = panel
    p.call("as.project.new", {"name": "Order A"}, lambda r: p.refresh_state())
    p.call("as.track.add", {"kind": "audio", "name": "Edited"}, None)
    p.call("as.project.save", {}, None)                             # the three go out at once ...
    p.call("as.project.new", {"name": "Order B"}, lambda r: p.refresh_state())
    _wait(qtbot, p, lambda: p.project is not None and p.project.get("name") == "Order B", timeout=30000)
    man = _json.load(open(os.path.join(p.state_dir, "Order A.dkpas", "manifest.json"), encoding="utf-8"))
    assert any(t["name"] == "Edited" for t in man["session"]["tracks"])     # ... and ran in this order
    # unsaved changes: the studio refuses to replace the project without the caller's decision
    p.call("as.track.add", {"kind": "aux", "name": "Unsaved"}, lambda r: p.refresh_state())
    _wait(qtbot, p, lambda: p.project.get("dirty") is True, timeout=20000)
    with pytest.raises(CommandError) as e:
        REGISTRY.execute("as.project.new", {"name": "Order C"})
    assert e.value.code == "context_unavailable" and "unsaved" in e.value.message
    # the panel asks: Cancel keeps everything as it is
    monkeypatch.setattr(QInputDialog, "getText", staticmethod(lambda *a, **k: ("Order C", True)))
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Cancel))
    p.new_project()
    qtbot.wait(1500)
    assert p.project.get("name") == "Order B" and not os.path.exists(os.path.join(p.state_dir, "Order C.dkpas"))
    # Save: the changes are saved first, then the new project is created
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Save))
    p.new_project()
    _wait(qtbot, p, lambda: p.project.get("name") == "Order C", timeout=30000)
    man = _json.load(open(os.path.join(p.state_dir, "Order B.dkpas", "manifest.json"), encoding="utf-8"))
    assert any(t["name"] == "Unsaved" for t in man["session"]["tracks"])


def _link_dir(target, link):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(str(target), str(link), target_is_directory=True)


def _unlink_dir(link):
    try:
        os.rmdir(link)
    except OSError:
        os.unlink(link)


def test_the_panel_copies_and_writes_only_inside_the_studio_folder(panel, qtbot, tmp_path, dialogs):
    """Audit R1-6: the export path comes from the sandboxed studio and the inbox folder is writable by it. DKP OS
    never copies a file outside the studio's folder or behind a link there, and never writes the user's file through
    a link the studio put in place of inbox/."""
    w, p = panel
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(b"PRIVATE KEY")
    dialogs.save_path = str(tmp_path / "leak.txt")
    p.last_export = str(outside / "secret.txt")                          # what a compromised studio could report
    p.copy_export()
    assert p.status.text().startswith("Копия не сохранена"), p.status.text()
    link = os.path.join(p.state_dir, "exports-link")
    _link_dir(outside, link)
    try:
        p.last_export = os.path.join(link, "secret.txt")
        p.copy_export()
        assert p.status.text().startswith("Копия не сохранена"), p.status.text()
    finally:
        _unlink_dir(link)
    assert not os.path.exists(dialogs.save_path)
    assert not [c for c in dialogs.calls if c[0] == "save_dialog"]
    # the inbox replaced by a link to another folder: the import is refused, nothing is written there
    inbox = os.path.join(p.state_dir, "inbox")
    if os.path.isdir(inbox) and not os.path.islink(inbox):
        import shutil
        shutil.rmtree(inbox)
    target = tmp_path / "autostart"
    target.mkdir()
    _link_dir(target, inbox)
    try:
        src = tmp_path / "song.wav"
        src.write_bytes(b"RIFF user audio")
        p.import_file(str(src), "no-track")
        assert p.status.text().startswith("Импорт отклонён"), p.status.text()
        assert os.listdir(target) == []
    finally:
        _unlink_dir(inbox)
