# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Звуковые устройства для подсистемы в песочнице (DKP-DEV-011-R1, этап B): Audio Studio работает в изолированном
процессе без доступа к устройствам, а звук идёт через доверенный брокер DKP OS по правам ``audio.playback`` /
``audio.record`` с записью в аудит. Здесь брокер работает на испытательном такте (``DKP_AUDIO_TEST_CLOCK``), не на
звуковой карте; физические испытания — modules/dkp-as/tools/physical_audio_test.py.

Проверяется: без прав устройство не открывается; с правами — воспроизведение и запись из песочницы через брокер
(дубль попадает в проект, кадры не теряются); открытие и закрытие — в аудите; остановка, отключение и падение
модуля освобождают устройство (процесс брокера завершается)."""
import os
import time

import pytest

from tests.test_audio_studio import MID, _need_isolated, _project


@pytest.fixture
def audio_with(main_window, monkeypatch):
    monkeypatch.setenv("DKP_AUDIO_TEST_CLOCK", "1")
    from dkpreadeditor.core import audio_broker
    if audio_broker.broker_path() is None:
        pytest.skip("PLATFORM: audio broker not built (modules/dkp-as/tools/build_native.py)")
    w = main_window
    _need_isolated(w)
    w.modules.discover()

    def start(grants):
        w.modules.enable(MID, grants)
        info = w.modules.activate(MID)
        assert info["state"] == "active", info
        return w.modules._handles[MID][1]
    yield w, start
    if MID in w.modules._handles:
        w.modules.deactivate(MID)
    w.modules.disable(MID)


def _brokers(handle):
    return [p for p, _r, _i in handle.audio._streams.values()]


def test_without_permission_no_device_is_opened(audio_with):
    from dkpreadeditor.core.commands import REGISTRY, CommandError
    w, start = audio_with
    handle = start([])
    devs = REGISTRY.execute("as.audio.devices")
    assert devs["physical"] == [] and devs["error"]                    # honestly refused, not an empty success
    with pytest.raises(CommandError) as e:
        REGISTRY.execute("as.audio.select", {"device_id": "test-clock", "mode": 1})
    assert e.value.code == "permission_denied"
    assert _brokers(handle) == []


def test_play_and_record_from_the_sandbox_through_the_broker(audio_with):
    from dkpreadeditor.core.commands import REGISTRY
    w, start = audio_with
    handle = start(["audio.playback", "audio.record"])
    devs = REGISTRY.execute("as.audio.devices")
    assert {d["id"] for d in devs["physical"]} == {"test-clock"} and devs["error"] is None
    dest = os.path.join(handle.state_dir, "proj.dkpas")
    _project(dest)
    REGISTRY.execute("as.project.open", {"path": "proj.dkpas"})
    sel = REGISTRY.execute("as.audio.select", {"device_id": "test-clock+test-clock", "mode": 3})
    assert sel["test"] is False                                          # a broker stream, not the fakeA driver
    REGISTRY.execute("as.transport.play")
    time.sleep(0.6)
    assert len(_brokers(handle)) == 1 and _brokers(handle)[0].poll() is None
    REGISTRY.execute("as.transport.stop")
    assert _brokers(handle) == []                                        # stop released the device
    REGISTRY.execute("as.track.arm", {"track_id": "t1", "armed": True, "monitor": "auto"})
    rec = REGISTRY.execute("as.record.start")
    assert rec["state"] == "recording"
    time.sleep(1.0)
    res = REGISTRY.execute("as.record.stop")
    assert res.get("frames", 0) > 30000 and res.get("dropped", 0) == 0, res
    assert _brokers(handle) == []
    ops = [r.operation for r in w.core.audit.query()]
    assert ops.count("module.audio.open") >= 2 and ops.count("module.audio.close") >= 2


def test_disable_and_crash_stop_the_broker(audio_with):
    from dkpreadeditor.core.commands import REGISTRY
    w, start = audio_with
    handle = start(["audio.playback"])
    REGISTRY.execute("as.audio.select", {"device_id": "test-clock", "mode": 1})
    REGISTRY.execute("as.transport.play")
    time.sleep(0.3)
    procs = _brokers(handle)
    assert len(procs) == 1 and procs[0].poll() is None
    w.modules.deactivate(MID)                                            # disable: the broker stops
    assert procs[0].wait(timeout=10) is not None
    handle = start(["audio.playback"])
    REGISTRY.execute("as.audio.select", {"device_id": "test-clock", "mode": 1})
    REGISTRY.execute("as.transport.play")
    time.sleep(0.3)
    procs = _brokers(handle)
    assert len(procs) == 1
    handle.service.stop(grace=0.5, reason="test: module crash")          # the module process dies
    assert procs[0].wait(timeout=10) is not None                          # and DKP OS stops its broker
