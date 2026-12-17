# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-AS Qt6 desktop application.

Screens: arrangement timeline, transport + meters, track inspector, piano
roll, mixer, device chain, automation lanes, export dialog. All edits go
through the command layer (UndoStack); the view reads session snapshots.
"""
from __future__ import annotations

import hashlib
import os
import sys
import math
import tempfile
from dataclasses import field
from typing import Optional

import numpy as np

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt, Signal, QRectF, QPointF
from PySide6.QtGui import QPainter, QColor, QPen, QBrush, QAction, QKeySequence

from ..domain.model import (
    Session, Track, Clip, Take, Asset, TempoMap, TempoEvent, TimeSignature,
    RenderSpec, DeviceState, TRACK_AUDIO, TRACK_INSTRUMENT, TRACK_MASTER,
    TRACK_MIDI, TRACK_GROUP, TRACK_AUX, ASSET_KIND_AUDIO, ASSET_KIND_MIDI,
)
from ..domain.undo import UndoStack, Command, cmd_add_track, cmd_set_gain, cmd_add_clip, cmd_move_clip
from ..engine import CompiledGraph, RenderEngine
from ..formats import AudioData, write_audio, read_audio, save_session, load_session
from ..util import db_to_gain
from ..application.project_store import same_path


# --------------------------------------------------------------------------
# Timeline widget (arrangement view)
# --------------------------------------------------------------------------

class TimelineWidget(QtWidgets.QWidget):
    """Arrangement timeline: tracks as rows, clips as colored rectangles.
    Supports add-track, add-clip (drag from browser), move/split/trim/delete,
    zoom/scroll, snap/grid."""

    clip_added = Signal(str, int, int)   # track_id, start_tick, length_ticks
    clip_moved = Signal(str, int)        # clip_id, delta_ticks
    track_added = Signal(str)            # track kind

    def __init__(self, session: Session, parent=None):
        super().__init__(parent)
        self.session = session
        self.ppq = session.ppq
        self.px_per_tick = 0.05
        self.track_h = 48
        self.snap_ticks = 120  # 1/8 note at 960 ppq
        self.setMouseTracking(True)
        self.setMinimumSize(600, 300)
        self._drag_clip: Optional[str] = None
        self._drag_start_x = 0

    def max_tick(self) -> int:
        end = 0
        for c in self.session.clips:
            e = c.start_tick + c.length_ticks
            if e > end: end = e
        return max(end, self.ppq * 16)

    def track_at_y(self, y: int) -> Optional[Track]:
        idx = (y - 24) // self.track_h
        tracks = [t for t in self.session.tracks if t.kind != TRACK_MASTER]
        if 0 <= idx < len(tracks):
            return tracks[idx]
        return None

    def tick_at_x(self, x: int) -> int:
        return int(x / self.px_per_tick / self.snap_ticks) * self.snap_ticks

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#1a1d23"))
        # ruler
        p.setPen(QColor("#8b929e")); p.setFont(QtGui.QFont("Sans", 8))
        max_t = self.max_tick()
        for tk in range(0, max_t + 1, self.ppq):
            x = int(tk * self.px_per_tick)
            if x > w: break
            p.drawLine(x, 0, x, 20)
            p.drawText(x + 2, 14, f"{tk // self.ppq + 1}")
        # tracks
        tracks = [t for t in self.session.tracks if t.kind != TRACK_MASTER]
        y = 24
        for tr in tracks:
            p.setPen(QColor("#3a4150")); p.drawLine(0, y, w, y)
            p.setBrush(QBrush(QColor("#232730")))
            p.fillRect(0, y, w, self.track_h, QColor("#232730"))
            p.setPen(QColor(tr.color)); p.drawLine(0, y, 3, y + self.track_h)
            # clips
            for c in self.session.clips:
                if c.track_id != tr.id: continue
                x = int(c.start_tick * self.px_per_tick)
                cw = max(3, int(c.length_ticks * self.px_per_tick))
                color = QColor("#4ad97a") if c.kind in ("midi", "instrument") else QColor("#4a90d9")
                p.setBrush(QBrush(color)); p.setPen(QPen(QColor("#fff"), 1))
                p.drawRect(x, y + 6, cw, self.track_h - 12)
                p.setPen(QColor("#fff")); p.setFont(QtGui.QFont("Sans", 7))
                p.drawText(x + 3, y + 20, c.name or c.kind)
            y += self.track_h
        p.end()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            tr = self.track_at_y(ev.position().y())
            if tr:
                tk = self.tick_at_x(ev.position().x())
                # add a clip via command layer (handled by main window)
                self.clip_added.emit(tr.id, tk, self.ppq * 2)
        elif ev.button() == Qt.RightButton:
            # context: add track
            self.track_added.emit(TRACK_AUDIO)

    def mouseMoveEvent(self, ev):
        pass


# --------------------------------------------------------------------------
# Piano roll widget
# --------------------------------------------------------------------------

class PianoRollWidget(QtWidgets.QWidget):
    """Piano roll: rows = MIDI notes (0..127), columns = ticks. Click to add
    a note; the note is added to the selected MIDI/instrument clip."""

    note_added = Signal(int, int, int, int)  # midi, start_tick, length, velocity

    def __init__(self, parent=None):
        super().__init__(parent)
        self.notes = []  # list of (start, length, midi, vel)
        self.px_per_tick = 0.1
        self.row_h = 6
        self.snap = 120
        self.setMinimumSize(400, 300)

    def paintEvent(self, ev):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#15171c"))
        # keyboard
        for n in range(0, 128):
            y = (127 - n) * self.row_h
            if n % 12 in (1, 3, 6, 8, 10):
                p.fillRect(0, y, self.width(), self.row_h, QColor("#1f2229"))
            else:
                p.fillRect(0, y, self.width(), self.row_h, QColor("#262a33"))
        # grid
        p.setPen(QColor("#3a4150"))
        for tk in range(0, int(self.width() / self.px_per_tick) + 1, self.snap):
            x = int(tk * self.px_per_tick)
            p.drawLine(x, 0, x, self.height())
        # notes
        for (start, length, midi, vel) in self.notes:
            x = int(start * self.px_per_tick)
            w = max(2, int(length * self.px_per_tick))
            y = (127 - midi) * self.row_h
            p.setBrush(QBrush(QColor("#4ad97a"))); p.setPen(Qt.NoPen)
            p.drawRect(x, y + 1, w, self.row_h - 2)
        p.end()

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton:
            midi = 127 - int(ev.position().y() / self.row_h)
            midi = max(0, min(127, midi))
            tk = int(ev.position().x() / self.px_per_tick / self.snap) * self.snap
            length = self.snap
            self.notes.append((tk, length, midi, 100))
            self.note_added.emit(midi, tk, length, 100)
            self.update()


# --------------------------------------------------------------------------
# Mixer strip widget
# --------------------------------------------------------------------------

class MixerStrip(QtWidgets.QWidget):
    """One mixer channel: fader, pan knob, mute/solo, meter."""

    gain_changed = Signal(str, float)
    mute_changed = Signal(str, bool)
    solo_changed = Signal(str, bool)
    pan_changed = Signal(str, float)

    def __init__(self, track: Track, parent=None):
        super().__init__(parent)
        self.track = track
        self.setFixedWidth(90)
        lay = QtWidgets.QVBoxLayout(self)
        name = QtWidgets.QLabel(track.name); name.setWordWrap(True)
        lay.addWidget(name)
        self.mute = QtWidgets.QCheckBox("M"); self.solo = QtWidgets.QCheckBox("S")
        self.mute.setChecked(bool(track.muted)); self.solo.setChecked(bool(track.solo))
        row = QtWidgets.QHBoxLayout(); row.addWidget(self.mute); row.addWidget(self.solo)
        lay.addLayout(row)
        self.pan = QtWidgets.QDial(); self.pan.setRange(-100, 100); self.pan.setValue(int(track.pan * 100))
        self.pan.setFixedHeight(40)
        lay.addWidget(self.pan)
        self.fader = QtWidgets.QSlider(Qt.Vertical)
        self.fader.setRange(-600, 60); self.fader.setValue(int(track.gain_db * 10))
        self.fader.setFixedHeight(120)
        lay.addWidget(self.fader)
        self.meter = QtWidgets.QProgressBar(); self.meter.setRange(0, 100); self.meter.setTextVisible(False)
        self.meter.setFixedHeight(10)
        lay.addWidget(self.meter)
        self.fader.valueChanged.connect(lambda v: self.gain_changed.emit(track.id, v / 10.0))
        self.mute.toggled.connect(lambda v: self.mute_changed.emit(track.id, v))
        self.solo.toggled.connect(lambda v: self.solo_changed.emit(track.id, v))
        self.pan.valueChanged.connect(lambda v: self.pan_changed.emit(track.id, v / 100.0))

    def set_meter(self, rms_db: float):
        v = int(max(0, min(100, (rms_db + 60) / 60 * 100)))
        self.meter.setValue(v)


# --------------------------------------------------------------------------
# Transport bar
# --------------------------------------------------------------------------

class TransportBar(QtWidgets.QWidget):
    play_clicked = Signal(); stop_clicked = Signal(); record_clicked = Signal()
    render_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QtWidgets.QHBoxLayout(self)
        self.play = QtWidgets.QPushButton("▶"); self.play.setCheckable(True)
        self.stop = QtWidgets.QPushButton("■")
        self.rec = QtWidgets.QPushButton("●"); self.rec.setCheckable(True)
        self.render = QtWidgets.QPushButton("Render")
        self.pos = QtWidgets.QLabel("0:00.000")
        for b in (self.play, self.stop, self.rec, self.render):
            lay.addWidget(b)
        lay.addWidget(self.pos)
        lay.addStretch()
        self.play.clicked.connect(self.play_clicked)
        self.stop.clicked.connect(self.stop_clicked)
        self.rec.clicked.connect(self.record_clicked)
        self.render.clicked.connect(self.render_clicked)

    def set_position(self, sample: int, sr: int):
        s = sample / sr
        self.pos.setText(f"{int(s//60)}:{s%60:06.3f}")


# --------------------------------------------------------------------------
# Main window
# --------------------------------------------------------------------------

class AudioSettingsDialog(QtWidgets.QDialog):
    """Audio Settings (D3, AS8R-03): physical devices by stable id with the system default first, mode
    (playback / record = duplex / capture), and the explicit test drivers in their own, visibly marked group.
    Nothing is opened here — the device is used only when the user presses Play or Record."""

    MODES = (("Playback", 1), ("Record + monitor (duplex)", 3), ("Record only (capture)", 2))

    def __init__(self, controller, current=None, parent=None):
        super().__init__(parent)
        from ..application import DeviceConfig
        self.setWindowTitle("Audio Settings")
        self._ctrl = controller
        self._DeviceConfig = DeviceConfig
        info = controller.list_devices()
        self.devices = info
        lay = QtWidgets.QFormLayout(self)
        self.mode = QtWidgets.QComboBox()
        for label, mode in self.MODES:
            self.mode.addItem(label, mode)
        self.device = QtWidgets.QComboBox()
        self.note = QtWidgets.QLabel()
        self.note.setWordWrap(True)
        lay.addRow("Mode", self.mode)
        lay.addRow("Device", self.device)
        lay.addRow(self.note)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok
                                             | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addRow(buttons)
        self.mode.currentIndexChanged.connect(self._fill)
        if current is not None:
            k = self.mode.findData(int(current.mode))
            self.mode.setCurrentIndex(k if k >= 0 else 0)
        self._fill()
        if current is not None:
            for i in range(self.device.count()):
                d = self.device.itemData(i)
                if d and d.get("id") == current.device_id and d.get("test") == current.is_test_device:
                    self.device.setCurrentIndex(i)
                    break

    def _fill(self):
        mode = int(self.mode.currentData())
        self.device.clear()
        want_out, want_in = mode in (1, 3), mode in (2, 3)
        physical = [d for d in self.devices["physical"]
                    if (want_out and d["output"] and mode != 2) or (want_in and d["input"] and mode == 2)]
        default_label = {1: "System default output", 2: "System default input",
                         3: "System default input + output"}[mode]
        self.device.addItem(default_label, {"id": None, "test": False, "name": default_label})
        for d in sorted(physical, key=lambda x: (not x["default"], x["name"])):
            self.device.addItem(f"{d['name']}{'  (default)' if d['default'] else ''}  [{d['backend']}]",
                                {"id": d["id"], "test": False, "name": d["name"]})
        self.device.insertSeparator(self.device.count())
        for t in self.devices["test"]:
            self.device.addItem(t["label"], {"id": t["id"], "test": True, "name": t["label"]})
        notes = []
        if self.devices.get("error"):
            notes.append(f"Device list unavailable: {self.devices['error']}")
        elif not self.devices["physical"]:
            notes.append("No physical audio device was found on this computer.")
        notes.append("[TEST] devices are synthetic test drivers, not sound cards.")
        self.note.setText("\n".join(notes))

    def config(self):
        mode = int(self.mode.currentData())
        d = self.device.currentData() or {"id": None, "test": False, "name": ""}
        if d["test"]:
            return self._DeviceConfig.test(d["id"], mode=mode)
        if d["id"] is None:
            return self._DeviceConfig.system_default(mode)
        return self._DeviceConfig.physical(d["id"], d["name"], mode=mode)


class MainWindow(QtWidgets.QMainWindow):
    """The DKP-AS desktop shell. All edits go through the UndoStack; the view
    reads session snapshots. Render/export drive the offline engine."""

    def __init__(self, session: Optional[Session] = None):
        super().__init__()
        self.setWindowTitle("DKP Audio Studio")
        self.resize(1200, 760)
        self.session = session or self._new_session()
        self.undo = UndoStack(self.session)
        # AS7-02 (7B): the single application controller. GUI transport/export/
        # mixer/record all go through it; the native graph is derived from the
        # current Session revision and the device is SELECTED (not hardcoded
        # "null"). self.undo aliases the controller's stack so existing edit
        # slots keep working.
        from ..application import StudioController, DeviceConfig
        self._ctrl = StudioController(self.session, project_root=getattr(self, "_project_root", None),
                                      asset_loader=None, block_size=256)
        self._ctrl.stack = self.undo  # share the GUI's stack identity
        self.undo.session = self.session
        # D3 (AS8R-03): the system default output until the user chooses in Audio Settings; a test driver
        # only by explicit choice (marked [TEST])
        self._device_config = DeviceConfig.system_default()
        self._recording = False
        # native runtime kept for back-compat with closeEvent; controller owns the real one
        self._native = None
        self._native_graph = None
        self._project_root = None
        from PySide6.QtCore import QTimer
        self._meter_timer = QTimer(self)
        self._meter_timer.timeout.connect(self._update_meters)

        central = QtWidgets.QWidget(); self.setCentralWidget(central)
        lay = QtWidgets.QVBoxLayout(central)

        # transport
        self.transport = TransportBar()
        lay.addWidget(self.transport)

        # tabs: arrangement, piano roll, mixer, inspector
        self.tabs = QtWidgets.QTabWidget()
        self.timeline = TimelineWidget(self.session)
        self.piano = PianoRollWidget()
        self.mixer_widget = QtWidgets.QWidget()
        self.inspector = QtWidgets.QTreeWidget()
        self.inspector.setHeaderLabels(["Param", "Value"])
        self.tabs.addTab(self.timeline, "Arrangement")
        self.tabs.addTab(self.piano, "Piano Roll")
        self.tabs.addTab(self.mixer_widget, "Mixer")
        self.tabs.addTab(self.inspector, "Inspector")
        lay.addWidget(self.tabs, stretch=1)

        # status
        self.status = self.statusBar()
        self.status.showMessage("Ready")

        self._build_mixer()
        self._build_menus()
        self._connect()

    def _new_session(self) -> Session:
        s = Session(id="gui-proj", name="Untitled", sample_rate=48000,
                    tempo_map=TempoMap(960, [TempoEvent(0, 120.0, TimeSignature(4, 4))]))
        s.tracks.append(Track(id="m", name="Master", kind=TRACK_MASTER, gain_db=-1.0))
        return s

    def _build_mixer(self):
        # AS7-03 (7I): reuse the existing layout instead of creating a new
        # QHBoxLayout on every refresh (which warned "already has a layout" and
        # stacked strips). Clear child widgets, then re-add from the model.
        lay = self.mixer_widget.layout()
        if lay is None:
            lay = QtWidgets.QHBoxLayout(self.mixer_widget)
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        for tr in self.session.tracks:
            strip = MixerStrip(tr)
            strip.gain_changed.connect(self._on_gain)
            strip.mute_changed.connect(self._on_mute)
            strip.solo_changed.connect(self._on_solo)
            strip.pan_changed.connect(self._on_pan)
            lay.addWidget(strip)
        lay.addStretch()

    def _build_menus(self):
        mb = self.menuBar()
        fm = mb.addMenu("File")
        fm.addAction(self._act("New", self._file_new, QKeySequence.New))
        fm.addAction(self._act("Open...", self._file_open, QKeySequence.Open))
        fm.addAction(self._act("Save", self._file_save, QKeySequence.Save))
        fm.addAction(self._act("Save As...", self._file_save_as, QKeySequence.SaveAs))
        fm.addAction(self._act("Export WAV...", self._export))
        em = mb.addMenu("Edit")
        em.addAction(self._act("Undo", self._undo, QKeySequence.Undo))
        em.addAction(self._act("Redo", self._redo, QKeySequence.Redo))
        em.addAction(self._act("Add Audio Track", lambda: self._add_track(TRACK_AUDIO)))
        em.addAction(self._act("Add MIDI Track", lambda: self._add_track(TRACK_INSTRUMENT)))
        am = mb.addMenu("Audio")
        self.audio_settings_action = self._act("Audio Settings...", self._audio_settings)
        am.addAction(self.audio_settings_action)

    def _act(self, name, slot, seq=None):
        a = QAction(name, self); a.triggered.connect(slot)
        if seq: a.setShortcut(seq)
        return a

    def _connect(self):
        self.transport.play_clicked.connect(self._play)
        self.transport.stop_clicked.connect(self._stop_playback)
        self.transport.render_clicked.connect(self._export)
        # AS7-09 (7F): the Record button is now wired (it was emitted but
        # connected to nothing in v0.6.0). Toggles start/stop_recording on the
        # controller, which drives the REAL C++ capture stream.
        self.transport.record_clicked.connect(self._record)
        self.timeline.clip_added.connect(self._add_clip)
        self.timeline.track_added.connect(self._add_track)
        self.piano.note_added.connect(self._on_piano_note)

    # ---- command layer (all edits via UndoStack) ----
    def _add_track(self, kind: str):
        tid = f"tr{len(self.session.tracks)}"
        tr = Track(id=tid, name=f"Track {len(self.session.tracks)}", kind=kind,
                   gain_db=0.0)
        if kind == TRACK_INSTRUMENT:
            tr.devices.append(DeviceState(id=f"d-{tid}", device_type="instrument:INST-SUB",
                name="Sub Synth", params={"osc1_type": 2, "filter_cutoff": 4000,
                "attack": 0.01, "release": 0.3, "master_db": -6}))
        self._edit(lambda: self._ctrl.execute_edit(cmd_add_track(tr)))
        self._refresh()

    def _add_clip(self, track_id: str, start_tick: int, length_ticks: int):
        cid = f"c{len(self.session.clips)}"
        clip = Clip(id=cid, track_id=track_id, start_tick=start_tick,
                    length_ticks=length_ticks, kind="midi",
                    name="clip")
        self._edit(lambda: self._ctrl.execute_edit(cmd_add_clip(clip)))
        self.timeline.update()

    # D4 (AS8R-04): every edit goes through the controller — one path for the model, the undo history, the
    # revision and the engine (mix edits: live parameters, structural edits: a new graph)
    def _edit(self, fn):
        from ..application.studio_controller import ControllerError
        try:
            rev = fn()
        except ControllerError as e:
            self.status.showMessage(f"Edit not applied ({e.code}): {e}")
            return None
        if self._ctrl.last_apply_error:
            self.status.showMessage(f"Edit saved, not yet audible: {self._ctrl.last_apply_error}")
        return rev

    def _on_gain(self, track_id: str, db: float):
        tr = next((t for t in self.session.tracks if t.id == track_id), None)
        if tr and self._edit(lambda: self._ctrl.set_gain(track_id, db)) is not None:
            self.status.showMessage(f"{track_id} gain {db:.1f} dB")

    def _on_solo(self, track_id: str, solo: bool):
        if self._edit(lambda: self._ctrl.set_solo(track_id, solo)) is not None:
            self.status.showMessage(f"{track_id} {'solo' if solo else 'solo off'}")

    def _on_pan(self, track_id: str, pan: float):
        if self._edit(lambda: self._ctrl.set_pan(track_id, pan)) is not None:
            self.status.showMessage(f"{track_id} pan {pan:+.2f}")

    def _on_mute(self, track_id: str, muted: bool):
        tr = next((t for t in self.session.tracks if t.id == track_id), None)
        if tr:
            # AS7-03 (7D): mute is now an undoable command through the controller,
            # not a direct field write (DEV-007 §4).
            self._ctrl.set_mute(track_id, muted)
            self.status.showMessage(f"{track_id} {'muted' if muted else 'unmuted'}")

    def _on_piano_note(self, midi: int, start_tick: int, length: int, velocity: int):
        # AS7-06 (7I): piano-roll edits PERSISTENT MIDI on the selected
        # instrument track's clip. Fixes two v0.6.0 defects: (1) the last note
        # was duplicated (the new note was prepended AND already in
        # self.piano.notes); (2) clip/asset creation bypassed the UndoStack.
        # Now new clip+asset are added via one undoable composite command.
        from ..domain.model import TRACK_INSTRUMENT, ASSET_KIND_MIDI
        from ..domain.undo import cmd_composite, cmd_add_asset, cmd_add_clip
        from ..midi import StandardMidiFile, MidiTrack, MidiEvent, write_smf_bytes, notes_to_events
        tr = next((t for t in self.session.tracks if t.kind == TRACK_INSTRUMENT), None)
        if tr is None:
            self.status.showMessage("Add an instrument track first")
            return
        # AS7-06 (7I): persist the note into the piano-roll note set ONCE
        # (de-duplicated by start_tick+midi). The v0.6.0 code prepended the new
        # note AND read self.piano.notes (which the mousePressEvent had already
        # appended to) -> the last note was doubled. Now there is a single
        # source of truth, and a direct programmatic call also persists the note.
        note_tuple = (start_tick, length, midi, velocity)
        if not any(n[0] == start_tick and n[2] == midi for n in self.piano.notes):
            self.piano.notes.append(note_tuple)
        # build the MIDI events from the piano-roll notes (single source).
        notes = [(s, s + l, 0, m, v) for (s, l, m, v) in self.piano.notes]
        evs = notes_to_events(notes) + [MidiEvent(960*4, "eot")]
        smf = StandardMidiFile(1, 960, [MidiTrack(name="t", events=evs)])
        smf_bytes = write_smf_bytes(smf)
        asset_id = f"midi-asset-{tr.id}"
        clip = next((c for c in self.session.clips if c.track_id == tr.id and c.kind == "instrument"), None)
        asset = next((a for a in self.session.assets if a.id == asset_id), None)
        if clip is None or asset is None:
            # create both as ONE undoable composite command.
            new_clip = Clip(id=f"midi-{len(self.session.clips)}", track_id=tr.id,
                            start_tick=0, length_ticks=960*4, kind="instrument", name="midi")
            new_asset = Asset(id=asset_id, kind=ASSET_KIND_MIDI, name=f"{tr.id}.mid",
                              rel_path=f"midi/{tr.id}.mid", sha256=hashlib.sha256(smf_bytes).hexdigest(),
                              size_bytes=len(smf_bytes))   # the record matches the bytes (an autosave checks it)
            new_clip.midi_asset_id = asset_id
            new_asset._smf_bytes = smf_bytes
            self._ctrl.execute_edit(cmd_composite(
                "piano_note_create", [cmd_add_asset(new_asset), cmd_add_clip(new_clip)]))
            self.status.showMessage(f"Added MIDI note {midi} to {tr.name} (new clip)")
        else:
            # existing clip/asset: refresh the SMF bytes (in-memory). Per-note
            # undo of an existing clip's SMF is a known limitation (the SMF is
            # regenerated from the full note set each edit); the create case
            # above IS undoable.
            # D4: an undoable edit through the controller (a new revision the engine hears), not an in-memory
            # write the engine never sees
            from ..domain.undo import Command
            old_bytes = getattr(asset, "_smf_bytes", None)

            def put(bytes_):
                def fn(s, _b=bytes_, _aid=asset_id, _cid=clip.id):
                    a = next(x for x in s.assets if x.id == _aid)
                    a._smf_bytes = _b
                    if _b is not None:
                        a.size_bytes = len(_b)
                        a.sha256 = hashlib.sha256(_b).hexdigest()
                    next(x for x in s.clips if x.id == _cid).midi_asset_id = _aid
                return fn
            self._edit(lambda: self._ctrl.execute_edit(
                Command(name="set_midi_notes", apply=put(smf_bytes), undo=put(old_bytes))))
            self.status.showMessage(f"Added MIDI note {midi} to {tr.name}")
        self._refresh()

    def closeEvent(self, ev):
        # AS7-02: shutdown the controller (stops transport, releases device,
        # destroys the live graph, drains capture). No orphan threads.
        try:
            self._ctrl.shutdown()
            self._native = None
        except Exception:
            pass
        super().closeEvent(ev)

    def _undo(self):
        if self._ctrl.undo(): self._refresh(); self.status.showMessage("Undo")

    def _redo(self):
        if self._ctrl.redo(): self._refresh(); self.status.showMessage("Redo")

    def _refresh(self):
        self.timeline.update()
        self._build_mixer()
        self._build_inspector()

    def _build_inspector(self):
        self.inspector.clear()
        for tr in self.session.tracks:
            top = QtWidgets.QTreeWidgetItem([tr.name, tr.kind])
            self.inspector.addTopLevelItem(top)
            for d in tr.devices:
                child = QtWidgets.QTreeWidgetItem([d.name, d.device_type])
                top.addChild(child)

    # ---- file ops ----
    def _adopt_session(self, session: Session, project_root: Optional[str] = None):
        """Swap the model. The controller adopts the new Session + a fresh
        UndoStack; the old transport is stopped first (DEV-007 §9). self.session
        and self.undo stay aliased to the controller's so every view reads one
        source of truth."""
        self._ctrl.stop()
        self.session = session
        self.undo = UndoStack(self.session)
        self._ctrl.session = session
        self._ctrl.stack = self.undo
        self._ctrl.project_root = project_root
        self._project_root = project_root
        self._ctrl._publish_revision()

    def _file_new(self):
        if not self._confirm_discard():
            return
        self._adopt_session(self._new_session())
        self._ctrl.saved_revision = int(self._ctrl.session.revision)
        self._ctrl.asset_issues = []
        self._refresh()

    # D2 (AS8R-02): Save / Save As / Open go through the controller and its transactional ProjectStore.
    def _file_save(self):
        """Save: in place into the current project folder (nothing deleted); a new project — Save As."""
        if self._ctrl.project_root:
            return self._save_to(None, replace=False)
        return self._file_save_as()

    def _file_save_as(self):
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save Project As", "", "DKP-AS project (*.dkpas)")
        if not path:
            return False
        if not path.endswith(".dkpas"):
            path += ".dkpas"
        replace = False
        if os.path.exists(path) and not same_path(path, self._ctrl.project_root):
            answer = QtWidgets.QMessageBox.question(
                self, "Save Project As",
                f"{path}\nalready exists. Replace it? The previous project is kept next to it "
                f"as a .replaced copy.",
                QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
                QtWidgets.QMessageBox.StandardButton.No)
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return False
            replace = True
        return self._save_to(path, replace=replace)

    def _save_to(self, path, replace: bool) -> bool:
        from ..application.studio_controller import ControllerError
        try:
            saved = self._ctrl.save_project(path, overwrite=replace) if path else self._ctrl.save_project()
        except ControllerError as e:
            self.status.showMessage(f"Not saved ({e.code}): {e}")
            QtWidgets.QMessageBox.warning(self, "Save Project", f"The project was not saved.\n\n{e}")
            return False
        self._project_root = self._ctrl.project_root
        kept = getattr(self._ctrl.last_save, "replaced_backup", None)
        self.status.showMessage(f"Saved {saved}" + (f" (previous project kept: {kept})" if kept else ""))
        return True

    def _confirm_discard(self) -> bool:
        if not self._ctrl.dirty:
            return True
        answer = QtWidgets.QMessageBox.question(
            self, "DKP Audio Studio", "The current project has unsaved changes. Discard them?",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No)
        return answer == QtWidgets.QMessageBox.StandardButton.Yes

    def _file_open(self):
        """A .dkpas project is a folder: the real folder picker; validation happens before the swap, an error
        leaves the current project, transport and audio as they were."""
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "Open Project (.dkpas folder)", "")
        if not path:
            return False
        return self.open_project_path(path)

    def open_project_path(self, path: str) -> bool:
        from ..application.studio_controller import ControllerError
        if not self._confirm_discard():
            return False
        try:
            info = self._ctrl.open_project(path)
        except ControllerError as e:
            self.status.showMessage(f"Not opened ({e.code}): {e}")
            QtWidgets.QMessageBox.warning(self, "Open Project", f"The project was not opened.\n\n{e}")
            return False
        self.session = self._ctrl.session
        self.undo = self._ctrl.stack
        self._project_root = self._ctrl.project_root
        self.timeline.session = self.session
        self._refresh()
        problems = info.get("asset_issues") or []
        if problems:
            self.status.showMessage(f"Opened {path}: {len(problems)} file(s) missing or changed — "
                                    "playback, export and save are blocked until they are restored")
        else:
            self.status.showMessage(f"Opened {path}")
        return True

    # ---- transport / render (drive the NATIVE runtime — AS-QA-003-01) ----
    def _play(self):
        # AS7-02/7D: Play goes through the controller, which compiles the graph
        # from the current revision and opens the SELECTED device (not a
        # hardcoded "null"). The default test device is fakeA (440 Hz) so a
        # headless/no-sound-card run still observes a real, distinguishable
        # stream; a physical device is chosen via Audio Settings (select_device).
        from ..native_bridge import is_available
        if not is_available():
            self.status.showMessage("Native engine unavailable; build libdkpas_engine.so")
            return
        try:
            self._ctrl.play(self._device_config)
            self._native = self._ctrl._engine  # back-compat for closeEvent/meters
            self.status.showMessage(f"Play ({self._device_config.label})")
            self._meter_timer.start(33)  # ~30 Hz meter/position updates
        except Exception as e:
            self.status.showMessage(f"Native transport error: {e!r}")

    def _stop_playback(self):
        try:
            st = self._ctrl.stop()
            self._meter_timer.stop()
            self.status.showMessage(f"Stopped @ {st.get('position', 0)}")
        except Exception as e:
            self.status.showMessage(f"Stop error: {e!r}")

    def _record(self):
        # AS7-09 (7F): toggle the REAL C++ capture stream via the controller.
        # On stop, a successful capture commits Asset+Take+Clip as ONE undoable
        # command; an I/O error (short write / disk limit) is a typed failure
        # that commits nothing and leaves the old file unchanged.
        import tempfile
        if not self._recording:
            # D6: the controller stores the take inside the project folder (assets/rec/<id>.wav)
            try:
                info = self._ctrl.start_recording(None, self._device_config)
                dest = info["destination"]
                self._recording = True
                self.transport.rec.setChecked(True)
                self.status.showMessage(f"Recording -> {dest}")
            except Exception as e:
                self.status.showMessage(f"Record error: {e!r}")
        else:
            try:
                res = self._ctrl.stop_recording()
                self._recording = False
                self.transport.rec.setChecked(False)
                self._refresh()
                self.status.showMessage(
                    f"Captured {res['frames']} frames -> {res['asset_id']} (rev {res['revision']})")
            except Exception as e:
                self._recording = False
                self.transport.rec.setChecked(False)
                self.status.showMessage(f"Capture failed (no asset committed): {e!r}")

    def _audio_settings(self):
        dlg = AudioSettingsDialog(self._ctrl, self._device_config, self)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
            self.set_audio_device(dlg.config())
            return True
        return False

    def set_audio_device(self, cfg):
        """Confirm a device choice (Audio Settings). Takes effect at the next Play/Record."""
        self._device_config = cfg
        self._ctrl.select_device(cfg)
        self.status.showMessage(f"Audio device: {cfg.label}")

    def _update_meters(self):
        # AS7-03 (7D): read REAL native meters + position via the controller
        # (poll_meter), not stale Python-side fields. Per-strip meters come from
        # the corresponding bus level; without per-bus metering in the C++ API
        # yet, strips show the master bus level (honest — not a fake per-track
        # value). DEV-007 §4: "_update_meters must call poll_meter".
        if self._ctrl._engine is None:
            return
        st = self._ctrl.status()
        if st.get("device_lost"):
            # D3: the device disappeared (unplugged, reroute failed) — stop and say so; no silent switch
            self._meter_timer.stop()
            self._ctrl.stop()
            self.status.showMessage("Audio device lost — playback stopped. Choose a device in Audio Settings.")
            return
        self.transport.set_position(int(st.get("position", 0)), self.session.sample_rate)
        ml = st.get("meter_l", -120.0); mr = st.get("meter_r", -120.0)
        master_level = max(ml, mr)
        for i in range(self.mixer_widget.layout().count()):
            w = self.mixer_widget.layout().itemAt(i).widget()
            if hasattr(w, "set_meter"):
                w.set_meter(master_level)

    def _export(self):
        # AS7-04 (7C): export goes through the controller, which uses
        # make_render_plan (clips + tail, NO hardcoded 4s) and renders from an
        # immutable snapshot into a NEW native graph — the live engine is never
        # mutated by export. Atomic temp->dest commit only on success.
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export WAV", "", "WAV (*.wav)")
        if not path:
            return
        try:
            res = self._ctrl.export(path)
            self.status.showMessage(
                f"Exported {res.frames} frames @ {res.sample_rate} Hz "
                f"(rev {res.revision}, {res.bytes} B) -> {path}")
        except Exception as e:
            self.status.showMessage(f"Export error: {e!r}")

    def _loader(self):
        """Assets of the current project through the controller: SHA-256 verified, no cwd fallback, no
        absolute paths (D2)."""
        return self._ctrl.loader()

    # ---- programmatic API for offscreen tests ----
    def add_track(self, kind=TRACK_AUDIO):
        self._add_track(kind)
    def add_clip(self, track_id, start, length):
        self._add_clip(track_id, start, length)
    def render_to(self, path):
        # AS7-04 (7C): programmatic render goes through the controller (the same
        # path as the GUI Export action), so it uses make_render_plan and the
        # immutable-snapshot native graph — NO hardcoded 4s. Returns the
        # read-back AudioData for test assertions. If native is unavailable the
        # Python oracle is used HONESTLY (this is a diagnostic/CLI path, not a
        # hidden production fallback).
        from ..native_bridge import is_available
        if not is_available():
            g = CompiledGraph(self.session, self._loader(), block_size=1024)
            eng = RenderEngine(g, self.session.render_spec, block_size=1024)
            out = eng.render()
            write_audio(path, out, bit_depth=24, format="WAV", overwrite=True)
            return out
        res = self._ctrl.export(path, use_native=True)
        from ..formats import read_audio as _ra
        return _ra(res.path)


def run_app(argv=None):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(argv or sys.argv)
    w = MainWindow()
    w.show()
    return app.exec()


if __name__ == "__main__":
    run_app()
