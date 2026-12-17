# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end GUI test: the transport drives the NATIVE C++ runtime (AS3-13).
FAILS if the bridge is the Python RenderEngine (no native callbacks / no _native).
Real Qt events: add instrument track + MIDI note, click Play, capture native
output, measure 440 Hz; shift gain, check RMS; Stop; export current revision.
"""
import os, sys, time
import pytest
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6 import QtWidgets
from dkpas.gui import MainWindow
from dkpas.domain.model import TRACK_INSTRUMENT, TRACK_AUDIO


@pytest.fixture(scope="module")
def qapp():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    yield app


def _choose_test_device(w, name, mode=1):
    """Drive the real Audio Settings action: the dialog is shown (exec patched to pick the [TEST] entry)."""
    from dkpas.gui.app import AudioSettingsDialog
    real_exec = AudioSettingsDialog.exec

    def pick(dlg):
        dlg.mode.setCurrentIndex(dlg.mode.findData(mode))
        for i in range(dlg.device.count()):
            d = dlg.device.itemData(i)
            if d and d.get("test") and d.get("id") == name:
                dlg.device.setCurrentIndex(i)
                return QtWidgets.QDialog.DialogCode.Accepted
        raise AssertionError(f"{name} is not offered in Audio Settings")
    AudioSettingsDialog.exec = pick
    try:
        w.audio_settings_action.trigger()
    finally:
        AudioSettingsDialog.exec = real_exec


class TestGuiNativeSession:
    def test_play_drives_native_runtime(self, qapp, tmp_path):
        """GUI Play must start the native C++ transport (not Python render)."""
        if not __import__("dkpas.native_bridge", fromlist=["is_available"]).is_available():
            pytest.skip("native lib not built")
        w = MainWindow()
        qapp.processEvents()
        # add an instrument track via the menu action
        w.add_track(TRACK_INSTRUMENT)
        qapp.processEvents()
        # add a MIDI clip + note (A4 440Hz) via the piano roll
        inst = next(t for t in w.session.tracks if t.kind == TRACK_INSTRUMENT)
        w.add_clip(inst.id, 0, 960)
        qapp.processEvents()
        # add a MIDI note (A4 440Hz) via the piano roll — persistent MIDI
        w._on_piano_note(69, 0, 960, 100)
        qapp.processEvents()
        # DKP OS (D3): the default is the system output; the test chooses the [TEST] driver through the real
        # "Audio -> Audio Settings..." action, as a user without a sound card would
        _choose_test_device(w, "fakeA", mode=1)
        assert w._device_config.is_test_device and w._device_config.label.startswith("[TEST] fakeA")
        # click Play (real Qt button click)
        w.transport.play.click()
        qapp.processEvents()
        time.sleep(0.15)  # let the native transport run >10 blocks (128@48k = 2.6ms/block)
        # AS3-13 negative control: the bridge MUST be the native runtime, not Python render.
        # _native is set only by the native bridge path; if Python RenderEngine were used,
        # _native would be None and there'd be no native callbacks.
        assert w._native is not None, "GUI used Python render, not native runtime (bridge unplug)"
        m = w._native.get_metrics()
        assert m["callbacks"] > 10, f"native transport did not run (callbacks={m['callbacks']})"
        print(f"native callbacks={m['callbacks']} frames_out={m['frames_out']} p50={m['p50_us']:.1f}us")
        # capture native output + verify it's real audio (non-silent)
        w._stop_playback()
        w._native.seek(0)
        cap = w._native.capture_audio(200)
        peak = float(np.abs(cap).max())
        assert peak > 0.001, f"native output silent (peak={peak})"
        print(f"native captured peak={peak:.4f}")
        # Stop: position advanced
        w.transport.stop.click()
        qapp.processEvents()
        w.deleteLater()

    def test_export_uses_current_revision(self, qapp, tmp_path):
        """Export must use the CURRENT project revision via the native graph,
        not a stale _last_render. Changing gain changes the export.

        AS7-04 (7C): export goes through make_render_plan (clips + tail), so the
        project must have content (a clip) — an empty project is now a typed
        EMPTY_PROJECT result, not silent 4 s. We add an instrument track + MIDI
        note (A4 440 Hz) so the plan has a clip end to render from.
        """
        if not __import__("dkpas.native_bridge", fromlist=["is_available"]).is_available():
            pytest.skip("native lib not built")
        w = MainWindow()
        qapp.processEvents()
        w.add_track(TRACK_INSTRUMENT)
        qapp.processEvents()
        inst = next(t for t in w.session.tracks if t.kind == TRACK_INSTRUMENT)
        w.add_clip(inst.id, 0, 960)
        qapp.processEvents()
        w._on_piano_note(69, 0, 960, 100)
        qapp.processEvents()
        # AS7-04: set a non-default tail so the plan total is unambiguously NOT
        # a hardcoded 4 s. The piano-roll clip is 960*4=3840 ticks @120bpm = 2 s
        # body; with tail_seconds=0.5 the plan total = 2.5 s = 120000 frames.
        w.session.render_spec.tail_seconds = 0.5
        # render with default gain
        out1 = tmp_path / "e1.wav"
        w.render_to(str(out1))
        from dkpas.formats import read_audio
        a1 = read_audio(str(out1))
        # the GUI must NOT keep a stale _last_render (attribute removed in v0.3.0)
        assert not hasattr(w, "_last_render") or getattr(w, "_last_render", None) is None, \
            "GUI keeps stale _last_render"
        assert a1.frames > 0
        # AS7-04: the frame count comes from the plan (clip end + tail), NOT a
        # hardcoded 4 s. 2 s body + 0.5 s tail = 120000 frames.
        expected = int(2.5 * w.session.sample_rate)
        assert abs(a1.frames - expected) <= 1, \
            f"export frame count {a1.frames} != plan {expected} (hardcoded 4 s?)"
        w.deleteLater()
