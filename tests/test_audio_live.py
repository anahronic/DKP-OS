# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live Audio Studio через настоящий хост модулей DKP OS (DKP-DEV-011-R1, этап E): сетка сессии собирается
командами модуля в изолированной песочнице, сцены запускаются на границе квантования (испытательное устройство
fakeA идёт в реальном времени), темп сцены попадает в проект, паника и остановки работают, транспорт
останавливается вместе с клипами. Посэмпловая точность и захват в аранжировку проверяются в
modules/dkp-as/dkpas_tests/test_r1_live.py и native/tests/test_r1_live.cpp."""
import os
import time

from tests.test_audio_studio import MID, _project, audio  # noqa: F401  (fixture)


SEEN = []


def _poll_until(pred, timeout=6.0):
    from dkpreadeditor.core.commands import REGISTRY
    t0 = time.monotonic()
    st = REGISTRY.execute("as.live.poll")
    SEEN.extend(st["events"])
    while not pred(st) and time.monotonic() - t0 < timeout:
        time.sleep(0.1)
        st = REGISTRY.execute("as.live.poll")
        SEEN.extend(st["events"])
    return st


def test_live_grid_built_and_played_from_the_sandbox(audio):
    from dkpreadeditor.core.commands import REGISTRY, CommandError
    w, handle = audio
    assert {"as.live.scene", "as.live.launch", "as.live.poll", "as.live.panic"} <= set(handle.commands)
    _project(os.path.join(handle.state_dir, "live.dkpas"))
    REGISTRY.execute("as.project.open", {"path": "live.dkpas"})
    REGISTRY.execute("as.live.slot.set", {"track_id": "t1", "scene": 0, "clip_id": "c1", "loop": True})
    REGISTRY.execute("as.live.scene.set", {"scene": 1, "name": "fast", "tempo": 100.0})
    REGISTRY.execute("as.live.slot.set", {"track_id": "t1", "scene": 1, "take_id": "k1", "launch_mode": "toggle"})
    REGISTRY.execute("as.live.quantization", {"value": "1/4"})
    try:
        REGISTRY.execute("as.live.launch", {"track_id": "t1", "scene": 5})
        raise AssertionError("an empty cell must be refused")
    except CommandError as e:
        assert e.code == "invalid_params"
    REGISTRY.execute("as.live.scene", {"scene": 0})               # starts the transport on the module's device
    st = _poll_until(lambda s: s["tracks"].get("t1", {}).get("playing") == 0)
    t1 = st["tracks"]["t1"]
    assert t1["playing"] == 0 and t1["started_at"] % 24000 == 0    # on a beat of 120 bpm at 48 kHz
    REGISTRY.execute("as.live.scene", {"scene": 1})
    st = _poll_until(lambda s: s["tracks"]["t1"].get("playing") == 1)
    assert st["tracks"]["t1"]["playing"] == 1
    tempo = [e for e in SEEN if e["kind"] == "tempo"]
    assert len(tempo) == 1 and tempo[0]["beat"] == 100.0 and tempo[0]["sample"] % 24000 == 0
    started = [e for e in SEEN if e["kind"] == "started" and e["slot"] == 1]
    assert started and started[0]["sample"] == tempo[0]["sample"]       # the scene and its tempo on one sample
    loud = REGISTRY.execute("as.meter.loudness")["loudness"]              # R1-F: the master's EBU Mode meter
    assert loud is not None and loud["momentary"] is not None and loud["momentary"] > -40.0, loud
    REGISTRY.execute("as.meter.control", {"op": "reset"})
    REGISTRY.execute("as.live.panic")
    st = _poll_until(lambda s: s["tracks"]["t1"].get("playing") is None)
    assert st["tracks"]["t1"]["playing"] is None
    REGISTRY.execute("as.transport.stop")
    assert REGISTRY.execute("as.status")["state"] == "stopped"
