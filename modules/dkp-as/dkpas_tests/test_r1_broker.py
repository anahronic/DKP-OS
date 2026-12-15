# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1-B: the engine in the sandbox and the DKP OS audio broker (outside it) exchange audio through the mapped ring
file. Here the broker runs its explicitly marked test clock (no sound card): a duplex stream with a frame-counter
ramp as input proves that every captured frame arrives once, in order, without inserted zeros; a killed broker is
detected as a lost device; malformed arguments and ring files are refused. Physical devices: test_r1_physical.py."""
import os
import struct
import subprocess
import sys
import time

import numpy as np
import pytest

from dkpas.native_bridge import NativeEngine, NativeGraph, _init_device_lib, is_available

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")
MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SR, CH, BS = 48000, 2, 256


def broker_exe():
    for sub in ("", "Release", "RelWithDebInfo"):
        for name in ("dkp_audio_broker.exe", "dkp_audio_broker"):
            p = os.path.join(MODULE, "native", "build", "audio_broker", sub, name)
            if os.path.isfile(p):
                return p
    pytest.skip("PLATFORM: audio broker not built")


def start_broker(ring, *extra):
    p = subprocess.Popen([broker_exe(), "--ring", ring, "--sr", str(SR), "--ch", str(CH), "--period", "256",
                          "--capacity", "16384", *extra], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL)
    line = p.stdout.readline()
    assert b'"ready":true' in line, line
    return p


def stop_broker(p):
    try:
        p.stdin.write(b"stop\n"); p.stdin.flush()
    except OSError:
        pass
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        p.kill(); p.wait()


def test_duplex_stream_through_the_broker_keeps_every_frame(tmp_path):
    ring = str(tmp_path / "audio.ring")
    p = start_broker(ring, "--test-null", "--play", "null", "--rec", "null")
    dev_lib = _init_device_lib()
    eng = NativeEngine(SR, CH, BS)
    g = NativeGraph(SR, CH)
    g.add_input("in", "master")                                          # passthrough: input -> output
    g.prepare()
    wav = str(tmp_path / "take.wav")
    try:
        eng.open(); assert eng.set_graph(g) == 0
        dev = dev_lib.dkpas_device_open(eng._e, ("shm:" + ring).encode(), 3)   # DKPAS_DEV_DUPLEX
        assert dev, "the engine refused the broker stream"
        assert int(_lib().dkpas_engine_start(eng._e)) == 0
        assert eng.start_capture_bridge(wav) == 0
        assert int(dev_lib.dkpas_device_start(dev)) == 0
        time.sleep(2.5)
        rc, written, dropped = eng.stop_capture_bridge()
        running, lost = _state(dev_lib, dev)
        dev_lib.dkpas_device_stop(dev); dev_lib.dkpas_device_close(dev)
        assert rc == 0 and dropped == 0 and running and not lost
        frames = written // CH
        assert frames > int(1.8 * SR)
        x = _read_pcm24(wav)
        ramp = x[:, 0]
        k0 = int(round(ramp[0] * 48000)) % 48000                         # the broker's counter at the first frame
        expect = ((k0 + np.arange(len(ramp))) % 48000) / 48000.0
        assert np.max(np.abs(ramp - expect)) < 2.0 / (1 << 23)           # every frame once, in order, no zeros
        assert np.max(np.abs(x[:, 1] + x[:, 0])) < 2.0 / (1 << 23)       # channels not swapped or shifted
    finally:
        eng.shutdown()
        stop_broker(p)


def test_a_killed_broker_is_a_lost_device(tmp_path):
    ring = str(tmp_path / "audio.ring")
    p = start_broker(ring, "--test-null", "--play", "null")
    dev_lib = _init_device_lib()
    eng = NativeEngine(SR, CH, BS)
    g = NativeGraph(SR, CH)
    g.add_oscillator("o", 440, 0, "master")
    g.prepare()
    try:
        eng.open(); eng.set_graph(g)
        dev = dev_lib.dkpas_device_open(eng._e, ("shm:" + ring).encode(), 1)
        assert dev
        _lib().dkpas_engine_start(eng._e)
        assert int(dev_lib.dkpas_device_start(dev)) == 0
        time.sleep(0.3)
        assert _state(dev_lib, dev) == (True, False)
        p.kill(); p.wait()
        deadline = time.time() + 3.0
        while time.time() < deadline and not _state(dev_lib, dev)[1]:
            time.sleep(0.05)
        assert _state(dev_lib, dev)[1], "a crashed broker must be reported as a lost device"
        dev_lib.dkpas_device_stop(dev); dev_lib.dkpas_device_close(dev)
    finally:
        eng.shutdown()
        if p.poll() is None:
            p.kill()


def test_broker_and_engine_refuse_bad_input(tmp_path):
    exe = broker_exe()
    assert subprocess.run([exe, "--ring", str(tmp_path / "r"), "--sr", "48000"], capture_output=True).returncode == 2
    assert subprocess.run([exe, "--bogus"], capture_output=True).returncode == 2
    r = subprocess.run([exe, "--ring", str(tmp_path / "r2"), "--play", "playback:0000000000000000:0"],
                       capture_output=True, timeout=30)
    assert r.returncode == 3                                             # an unknown device: no silent default
    bad = tmp_path / "bad.ring"
    bad.write_bytes(b"NOTDKP00" + bytes(4096))
    dev_lib = _init_device_lib()
    eng = NativeEngine(SR, CH, BS)
    try:
        eng.open()
        assert not dev_lib.dkpas_device_open(eng._e, ("shm:" + str(bad)).encode(), 1)
        ring = str(tmp_path / "mono.ring")
        p = subprocess.Popen([exe, "--ring", ring, "--sr", "44100", "--ch", "2", "--test-null", "--play", "null"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        p.stdout.readline()
        assert not dev_lib.dkpas_device_open(eng._e, ("shm:" + ring).encode(), 1)   # rate mismatch: refused
        stop_broker(p)
    finally:
        eng.shutdown()


def test_broker_stops_when_stdin_closes(tmp_path):
    p = start_broker(str(tmp_path / "a.ring"), "--test-null", "--play", "null")
    p.stdin.close()
    assert p.wait(timeout=5) == 0                                        # never outlives DKP OS


def _lib():
    from dkpas import native_bridge
    return native_bridge._LIB


def _state(dev_lib, dev):
    import ctypes
    r, l = ctypes.c_int(0), ctypes.c_int(0)
    dev_lib.dkpas_device_get_state(dev, ctypes.byref(r), ctypes.byref(l))
    return bool(r.value), bool(l.value)


def _read_pcm24(path):
    import wave
    with wave.open(path, "rb") as w:
        n, ch = w.getnframes(), w.getnchannels()
        raw = w.readframes(n)
    b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
    v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
    v = np.where(v >= 1 << 23, v - (1 << 24), v) / float(1 << 23)
    return v.reshape(-1, ch)


def test_broker_protocol_header_is_one_definition():
    """The broker (DKP OS code) and the engine (module code) compile the same protocol header."""
    repo = os.path.dirname(os.path.dirname(MODULE))
    a = os.path.join(MODULE, "native", "include", "dkpas", "audio_shm.h")
    b = os.path.join(repo, "dkpreadeditor", "native", "audio_broker", "dkp_audio_shm.h")
    assert open(a, "rb").read() == open(b, "rb").read()
