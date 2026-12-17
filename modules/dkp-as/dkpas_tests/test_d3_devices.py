# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""D3 / AS8R-03 (S-30): device list, explicit choice, no silent fallback, one producer per engine.

Supplier v0.7.0: the GUI defaulted to the fakeA test driver, the controller to the null driver, device ids
"playback/N" were ignored (always the default device), NativeEngine fell back to a Python paced loop, a repeated
Play could start a second producer. Physical devices are never opened by these tests (conftest guard); the
machine's device list is read only."""
import sys

import pytest

from dkpas.application import StudioController
from dkpas.application.studio_controller import (DEV_DUPLEX, DEV_PLAYBACK, ControllerError, DeviceConfig,
                                                 TEST_DEVICES)
from dkpas.native_bridge import NativeEngine, NativeError, is_available, list_devices

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")


def test_device_list_has_stable_ids_and_marks_test_drivers():
    a, b = list_devices(), list_devices()
    assert a == b                                            # stable between enumerations
    for d in a:
        kind = "playback" if d["output"] else "capture"
        assert d["id"].startswith(kind + ":") and len(d["id"].split(":")[1]) == 16 and d["backend"]
    assert sum(d["default"] for d in a if d["output"]) <= 1
    info = StudioController().list_devices()
    assert info["error"] is None and info["physical"] == a
    assert {t["id"] for t in info["test"]} == TEST_DEVICES
    assert all(t["label"].startswith("[TEST] ") for t in info["test"])


def test_default_device_is_the_system_output_not_a_test_driver():
    c = StudioController()
    cfg = c._effective_device()
    assert cfg == DeviceConfig.system_default() and not cfg.is_test_device and cfg.device_id is None
    t = DeviceConfig.test("fakeB")
    assert t.is_test_device and t.label.startswith("[TEST] fakeB") and t.device_id == "fakeB"
    with pytest.raises(ValueError):
        DeviceConfig.test("speakers")
    with pytest.raises(ValueError):
        DeviceConfig.physical("fakeA", "x")


@pytest.mark.allow_physical_audio_open
def test_unavailable_device_is_a_typed_error_without_fallback():
    c = StudioController()
    gone = DeviceConfig.physical("playback:0000000000000000:0", "Unplugged interface")
    with pytest.raises(ControllerError) as e:
        c.play(gone)                                         # resolves to nothing -> refused, nothing opened
    assert e.value.code == "device" and "not available" in str(e.value)
    st = c.status()
    assert st["state"] == "stopped" and c.device_state()["open"] is False
    c.shutdown()


def test_native_engine_has_no_python_transport_fallback():
    e = NativeEngine(48000, 2, 256)
    e._dev_lib = None
    with pytest.raises(NativeError):
        e._open_device("fakeA")
    assert getattr(e, "_transport_thread", None) is None
    e.shutdown()


class _Counting:
    def __init__(self, lib):
        self._lib, self.opened, self.closed = lib, 0, 0

    def __getattr__(self, name):
        return getattr(self._lib, name)

    def dkpas_device_open(self, *a):
        self.opened += 1
        return self._lib.dkpas_device_open(*a)

    def dkpas_device_close(self, d):
        self.closed += 1
        return self._lib.dkpas_device_close(d)


def test_one_producer_repeated_play_and_play_then_record(tmp_path):
    from dkpas_tests.test_as7_integration import _project_with_clip
    bundle, _sess = _project_with_clip(tmp_path)
    c = StudioController()
    c.open_project(bundle)
    c.session.track("t1").record_armed = True
    eng = c._ensure_engine()
    eng._dev_lib = counting = _Counting(eng._dev_lib)
    c.play(DeviceConfig.test("fakeA", mode=DEV_PLAYBACK))
    first = eng._device
    c.play()                                                 # repeated Play: same device, no second producer
    assert eng._device == first and counting.opened == 1
    assert c.device_state() == {"open": True, "running": True, "lost": False, "label": "[TEST] fakeA — 440 Hz "
                                                                                       "synthetic input"}
    c.start_recording(None, DeviceConfig.test("fakeA", mode=DEV_DUPLEX))
    assert counting.opened == 2 and counting.closed == 1     # the playback device was replaced, not doubled
    import time
    time.sleep(0.2)                                          # some input reaches the take
    c.stop_recording()
    c.shutdown()
    assert counting.closed == counting.opened                # every device closed exactly once


def test_audio_settings_dialog_offers_default_physical_and_marked_test_devices(qapp_d3):
    from dkpas.gui.app import AudioSettingsDialog
    c = StudioController()
    dlg = AudioSettingsDialog(c, None)
    labels = [dlg.device.itemText(i) for i in range(dlg.device.count())]
    assert labels[0] == "System default output"
    test_items = [l for l in labels if l.startswith("[TEST]")]
    assert len(test_items) == 3
    dlg.mode.setCurrentIndex(dlg.mode.findData(DEV_DUPLEX))
    assert dlg.device.itemText(0) == "System default input + output"
    assert dlg.config() == DeviceConfig.system_default(DEV_DUPLEX)
    for i in range(dlg.device.count()):
        d = dlg.device.itemData(i)
        if d and d.get("test") and d["id"] == "fakeB":
            dlg.device.setCurrentIndex(i)
    assert dlg.config() == DeviceConfig.test("fakeB", mode=DEV_DUPLEX)
    dlg.deleteLater()


@pytest.fixture(scope="module")
def qapp_d3():
    from PySide6 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
