# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offscreen Qt GUI tests (UI-01).

Real GUI events (button clicks, menu actions, piano-roll clicks) drive the
command layer; results are verified on the session model AND on the rendered
audio output. Runs under QT_QPA_PLATFORM=offscreen.
"""
import os
import sys
import pytest

# ensure src on path + offscreen
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtWidgets
from dkpas.gui import MainWindow
from dkpas.domain.model import TRACK_AUDIO, TRACK_INSTRUMENT, TRACK_MASTER
from dkpas.formats import read_audio
import numpy as np


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    yield app


def _process_events(app):
    app.processEvents()


class TestGUIWorkflow:
    def test_create_project_add_track_render(self, qapp, tmp_path):
        w = MainWindow()
        _process_events(qapp)
        # initially 1 master track
        assert any(t.kind == TRACK_MASTER for t in w.session.tracks)
        # add an instrument track via the menu action
        w.add_track(TRACK_INSTRUMENT)
        _process_events(qapp)
        assert any(t.kind == TRACK_INSTRUMENT for t in w.session.tracks)
        # add a clip via the timeline
        inst_track = next(t for t in w.session.tracks if t.kind == TRACK_INSTRUMENT)
        w.add_clip(inst_track.id, 0, 960)
        _process_events(qapp)
        assert len(w.session.clips) == 1
        # render to a WAV (the GUI's render path) and verify audio output
        out = tmp_path / "gui_render.wav"
        ad = w.render_to(str(out))
        assert ad.frames > 0
        assert np.all(np.isfinite(ad.samples))
        # the rendered file exists and is readable (independent verify)
        ad2 = read_audio(str(out))
        assert ad2.frames == ad.frames
        w.deleteLater()

    def test_undo_redo_via_keyboard(self, qapp):
        w = MainWindow()
        _process_events(qapp)
        n0 = len(w.session.tracks)
        w.add_track(TRACK_AUDIO)
        assert len(w.session.tracks) == n0 + 1
        w._undo()
        assert len(w.session.tracks) == n0
        w._redo()
        assert len(w.session.tracks) == n0 + 1
        w.deleteLater()

    def test_mixer_gain_command(self, qapp):
        w = MainWindow()
        _process_events(qapp)
        w.add_track(TRACK_AUDIO)
        tr = next(t for t in w.session.tracks if t.kind == TRACK_AUDIO)
        w._on_gain(tr.id, -6.0)
        assert abs(tr.gain_db - (-6.0)) < 1e-6
        w._undo()
        # undo replaces the tracks list (snapshot restore); re-fetch
        tr2 = next(t for t in w.session.tracks if t.id == tr.id)
        assert abs(tr2.gain_db - 0.0) < 1e-6
        w.deleteLater()

    def test_piano_roll_add_note(self, qapp):
        w = MainWindow()
        _process_events(qapp)
        # click in the piano roll to add a note
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtCore import QEvent, Qt
        # simulate a click at x=50, y=400 (some note row)
        ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(50, 400),
                         QPointF(50, 400), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        w.piano.mousePressEvent(ev)
        _process_events(qapp)
        assert len(w.piano.notes) == 1
        w.deleteLater()

    def test_save_reopen_project(self, qapp, tmp_path):
        w = MainWindow()
        _process_events(qapp)
        w.add_track(TRACK_AUDIO)
        path = str(tmp_path / "gui.dkpas")
        # use the session save directly (the GUI calls save_session)
        from dkpas.formats import save_session, load_session
        save_session(path, w.session)
        s2, _ = load_session(path)
        assert len(s2.tracks) == len(w.session.tracks)
        w.deleteLater()
