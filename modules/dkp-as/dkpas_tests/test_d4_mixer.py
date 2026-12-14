# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""D4 / AS8R-04 (S-30): one controller pipeline, live mix parameters, revisions acknowledged by the engine.

The engine is driven block by block (offline producer, no device) so the measurements are exact:
gain 0 -> -60 dB = ratio 0.001 ± 1 %, mute <= -120 dBFS, solo, pan, undo/redo audible, no graph swap for mix
edits (generation unchanged), a structural edit swaps the graph, BUSY retried, revision applied only after ack.
Negative control: with the parameter path disconnected the level does not change and the test notices."""
import sys

import numpy as np
import pytest

from dkpas.application import StudioController
from dkpas.domain.model import TRACK_AUDIO, Track
from dkpas.domain.undo import cmd_add_track
from dkpas.native_bridge import is_available

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")


def _rms(x):
    return float(np.sqrt(np.mean(np.asarray(x, dtype=np.float64) ** 2)))


def _setup(tmp_path):
    from dkpas_tests.test_as7_integration import _project_with_clip
    bundle, _ = _project_with_clip(tmp_path, clip_ticks=960, tail=0.0)
    c = StudioController()
    c.open_project(bundle)
    eng = c._ensure_engine()
    assert c._push_revision()            # the live graph (structural publication)
    eng.start()
    return c, eng


def _blocks(eng, n):
    return np.concatenate([eng.process_block(eng.bs).copy() for _ in range(n)])


def _left(x):
    return x[0::2]


def test_gain_minus_60_db_is_a_live_parameter_with_ack(tmp_path):
    c, eng = _setup(tmp_path)
    ref = _rms(_left(_blocks(eng, 8))[4 * eng.bs:])
    assert ref > 0.05
    gen0 = eng.get_metrics()["generation"]
    rev = c.set_gain("t1", -60.0)
    assert c.pending_revision == rev and c.applied_revision != rev        # not applied before the engine acks
    out = _blocks(eng, 8)
    c.status()
    assert c.applied_revision == rev and c.pending_revision is None
    ratio = _rms(_left(out)[2 * eng.bs:]) / ref
    assert abs(ratio - 0.001) <= 0.001 * 0.01, ratio
    assert eng.get_metrics()["generation"] == gen0                       # no graph swap, state kept
    c.shutdown()


def test_mute_solo_pan_undo_redo_are_audible_without_swap(tmp_path):
    c, eng = _setup(tmp_path)
    ref = _rms(_left(_blocks(eng, 6))[2 * eng.bs:])
    gen0 = eng.get_metrics()["generation"]
    c.set_mute("t1", True)
    muted = _blocks(eng, 4)[2 * eng.bs * 2:]
    assert np.max(np.abs(muted)) == 0.0                                  # exact silence (<= -120 dBFS)
    assert c.undo()                                                      # unmute
    back = _rms(_left(_blocks(eng, 6))[2 * eng.bs:])
    assert abs(back / ref - 1.0) < 0.01
    assert c.redo()                                                      # mute again
    assert np.max(np.abs(_blocks(eng, 4)[2 * eng.bs * 2:])) == 0.0
    assert c.undo()
    c.set_pan("t1", -1.0)                                                # hard left
    p = _blocks(eng, 6)[2 * eng.bs * 2:]
    # FIX-08 constant power: centre -3 dB per side, hard left 0 dB on the left -> x sqrt(2) against centre
    assert _rms(p[1::2]) < 1e-6 and abs(_rms(p[0::2]) / ref - 2 ** 0.5) < 0.01
    assert eng.get_metrics()["generation"] == gen0
    c.shutdown()


def test_solo_of_another_track_silences_this_one(tmp_path):
    c, eng = _setup(tmp_path)
    _blocks(eng, 4)
    rev = c.execute_edit(cmd_add_track(Track(id="t2", name="B", kind=TRACK_AUDIO)))   # structural
    gen0 = eng.get_metrics()["generation"]
    _blocks(eng, 2)
    assert eng.get_metrics()["generation"] == gen0 + 1 and c.applied_revision == rev  # a swap for topology
    c.set_solo("t2", True)
    assert np.max(np.abs(_blocks(eng, 4)[2 * eng.bs * 2:])) == 0.0
    c.set_solo("t2", False)
    assert _rms(_left(_blocks(eng, 4))[2 * eng.bs:]) > 0.05
    assert eng.get_metrics()["generation"] == gen0 + 1                   # solo: parameters only
    c.shutdown()


def test_busy_queue_keeps_the_revision_pending_and_retries(tmp_path, monkeypatch):
    c, eng = _setup(tmp_path)
    _blocks(eng, 2)
    real = type(eng).set_param
    monkeypatch.setattr(type(eng), "set_param", lambda self, *a: None)  # queue full
    rev = c.set_gain("t1", -20.0)
    assert c.pending_revision == rev and c.applied_revision != rev
    monkeypatch.setattr(type(eng), "set_param", real)
    c.status()                                                           # retry
    _blocks(eng, 2)
    c.status()
    assert c.applied_revision == rev and c.pending_revision is None
    c.shutdown()


def test_negative_control_disconnected_parameter_path_is_detected(tmp_path, monkeypatch):
    c, eng = _setup(tmp_path)
    ref = _rms(_left(_blocks(eng, 6))[2 * eng.bs:])
    monkeypatch.setattr(StudioController, "_push_params", lambda self, rev: True)   # path unplugged
    c.set_gain("t1", -60.0)
    level = _rms(_left(_blocks(eng, 6))[2 * eng.bs:]) / ref
    assert abs(level - 1.0) < 0.01          # nothing changed: the -60 dB assertion above would fail
    c.shutdown()


@pytest.fixture(scope="module")
def qapp_d4():
    from PySide6 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)


def test_gui_fader_and_mute_through_real_qt_signals(qapp_d4, tmp_path):
    from dkpas.gui import MainWindow
    from dkpas.gui.app import MixerStrip
    from dkpas_tests.test_as7_integration import _project_with_clip
    bundle, _ = _project_with_clip(tmp_path, clip_ticks=960, tail=0.0)
    w = MainWindow()
    assert w.open_project_path(bundle)
    eng = w._ctrl._ensure_engine()
    assert w._ctrl._push_revision()
    eng.start()
    ref = _rms(_left(_blocks(eng, 6))[2 * eng.bs:])
    strip = next(s for s in w.mixer_widget.findChildren(MixerStrip) if s.track.id == "t1")
    strip.fader.setValue(-600)                                           # the fader: -60.0 dB
    assert w.session.track("t1").gain_db == -60.0
    ratio = _rms(_left(_blocks(eng, 6))[2 * eng.bs:]) / ref
    assert abs(ratio - 0.001) <= 0.001 * 0.01, ratio
    w._undo()                                                            # Edit -> Undo: level back
    assert abs(_rms(_left(_blocks(eng, 6))[2 * eng.bs:]) / ref - 1.0) < 0.01
    strip = next(s for s in w.mixer_widget.findChildren(MixerStrip) if s.track.id == "t1")
    strip.mute.setChecked(True)
    assert np.max(np.abs(_blocks(eng, 4)[2 * eng.bs * 2:])) == 0.0
    w._ctrl.shutdown()
    w.deleteLater()
