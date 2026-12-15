# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""D5 / AS8R-05 (S-30): one render service for GUI, CLI and host.

>= 20 s serialized project, impulse at 12.5 s (sample-exact), mixed timebases with a tempo change, explicit start
offset, tail, exact frame counts, a late clip, formats checked by an independent reader (stdlib ``wave`` for PCM
WAV), unsupported options refused before writing, previous file kept on failure and cancel, CLI = controller
(same SHA-256), revision of the exported state, native vs the Python reference, and the original AS7-04 check:
a 15 s project + 2 s tail exported through the real GUI action (the supplier had replaced it by 2.5 s)."""
import hashlib
import os
import subprocess
import sys
import threading
import wave

import numpy as np
import pytest

from dkpas.application import StudioController
from dkpas.application.studio_controller import ControllerError
from dkpas.domain.model import (Asset, Clip, RenderSpec, Session, Take, TempoEvent, TempoMap, TimeSignature, Track,
                                TRACK_AUDIO, TRACK_MASTER)
from dkpas.formats import AudioData, save_session, write_audio
from dkpas.native_bridge import is_available

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")
SR = 48000
MODULE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _asset(bundle, rel, sig, aid):
    path = os.path.join(bundle, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_audio(path, AudioData(sig.reshape(1, -1).astype(np.float32), SR, 1, len(sig), format="WAV"),
                bit_depth=24, overwrite=True)
    raw = open(path, "rb").read()
    return Asset(id=aid, kind="audio", name=os.path.basename(rel), rel_path=rel,
                 sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw), sample_rate=SR, channels=1,
                 frames=len(sig), bit_depth=24)


def _impulse_project(tmp_path, tail=1.0):
    """20.5 s project: impulse clip (sample timebase) at 12.5 s, a beat-timebase sine clip after a tempo change,
    and a late clip ending at 20.5 s."""
    bundle = str(tmp_path / "imp.dkpas")
    os.makedirs(bundle)
    imp = np.zeros(SR, np.float32)
    imp[SR // 2] = 0.5                                       # impulse 0.5 s into a 1 s clip
    sine = (0.25 * np.sin(2 * np.pi * 440 * np.arange(SR) / SR)).astype(np.float32)
    a1 = _asset(bundle, "assets/imp/imp.wav", imp, "a_imp")
    a2 = _asset(bundle, "assets/sine/sine.wav", sine, "a_sine")
    tm = TempoMap(960, [TempoEvent(0, 120.0, TimeSignature(4, 4)), TempoEvent(960 * 8, 60.0, TimeSignature(4, 4))])
    s = Session(id="d5", name="D5", sample_rate=SR, tempo_map=tm,
                render_spec=RenderSpec(sample_rate=SR, channels=2, tail_seconds=tail))
    s.tracks = [Track(id="master", name="M", kind=TRACK_MASTER),
                Track(id="t1", name="Imp", kind=TRACK_AUDIO), Track(id="t2", name="Sine", kind=TRACK_AUDIO)]
    s.assets = [a1, a2]
    s.takes = [Take(id="k1", asset_id="a_imp", start_frame=0, length_frames=SR),
               Take(id="k2", asset_id="a_sine", start_frame=0, length_frames=SR)]
    # impulse clip: sample timebase, starts at 12.0 s -> impulse at 12.5 s
    # sine clip: beat timebase at tick 960*10: 8 beats @120 (4 s) + 2 beats @60 (2 s) = 6 s, length 1 beat @60
    # late clip: the impulse again at 19.5 s (sample timebase), ends at 20.5 s
    s.clips = [Clip(id="c1", track_id="t1", start_tick=12 * SR, length_ticks=SR, timebase="sample", kind="audio",
                    take_id="k1"),
               Clip(id="c2", track_id="t2", start_tick=960 * 10, length_ticks=960, timebase="beat", kind="audio",
                    take_id="k2"),
               Clip(id="c3", track_id="t1", start_tick=int(19.5 * SR), length_ticks=SR, timebase="sample",
                    kind="audio", take_id="k1")]
    save_session(bundle, s, overwrite=True)
    c = StudioController()
    c.open_project(bundle)
    return c, bundle


def _read_wav_pcm(path):
    """Independent reader (stdlib wave): frames, rate, channels, bits, left channel as floats."""
    with wave.open(path, "rb") as w:
        n, sr, ch, sw = w.getnframes(), w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(n)
    if sw == 3:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
        v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
        v = np.where(v >= 1 << 23, v - (1 << 24), v) / float(1 << 23)
    else:
        v = np.frombuffer(raw, "<i2") / 32768.0
    return n, sr, ch, sw * 8, v.reshape(-1, ch)


def test_impulse_position_frame_count_and_tail(tmp_path):
    c, _ = _impulse_project(tmp_path, tail=1.5)
    res = c.export(str(tmp_path / "full.wav"))
    n, sr, ch, bits, x = _read_wav_pcm(res.path)
    assert (sr, ch, bits) == (SR, 2, 24) and res.engine == "native"
    assert n == res.frames == int(20.5 * SR) + int(1.5 * SR)                # body to 20.5 s + 1.5 s tail
    peaks = np.flatnonzero(np.abs(x[:, 0]) > 0.3)
    assert list(peaks) == [int(12.5 * SR), int(20.0 * SR)], list(peaks)     # sample-exact, late clip included
    sine = x[6 * SR + 100:7 * SR - 100, 0]                                  # beat clip after the tempo change
    assert 0.11 < np.sqrt(np.mean(sine ** 2)) < 0.14            # 0.25/sqrt2 * 0.707 (FIX-08)
    assert np.abs(x[4 * SR:5 * SR, 0]).max() < 1e-6                         # nothing at 4..5 s (tempo applied)


def test_explicit_start_offset_with_preroll(tmp_path):
    c, _ = _impulse_project(tmp_path, tail=0.0)
    spec = RenderSpec(sample_rate=SR, channels=2, tail_seconds=0.0, start_tick=960 * 24, end_tick=960 * 28)
    # ticks 960*24..960*28: 8 beats @120 = 4 s, then 16 beats @60 = 16 s -> 20 s; end = 4 + 20 s = 24 s?
    plan_start = c.session.tempo_map.tick_to_seconds(960 * 24)
    res = c.export(str(tmp_path / "slice.wav"), spec)
    n, sr, ch, bits, x = _read_wav_pcm(res.path)
    assert n == res.frames == res.plan.total_frames
    peaks = np.flatnonzero(np.abs(x[:, 0]) > 0.3)
    expect = [round((t - plan_start) * SR) for t in (12.5, 20.0) if plan_start <= t < plan_start + n / SR]
    assert list(peaks) == expect, (list(peaks), expect, plan_start)


def test_formats_checked_by_reader_and_unsupported_refused(tmp_path):
    import soundfile as sf
    c, _ = _impulse_project(tmp_path, tail=0.0)
    for fmt, bits, subtype in (("FLAC", 16, "PCM_16"), ("AIFF", 24, "PCM_24"), ("WAV", 32, "FLOAT"),
                               ("WAV", 16, "PCM_16")):
        out = str(tmp_path / f"o_{fmt}_{bits}.{fmt.lower()}")
        res = c.export(out, RenderSpec(sample_rate=SR, channels=2, bit_depth=bits, format=fmt, tail_seconds=0.0))
        info = sf.info(out)
        assert (info.format, info.subtype, info.samplerate, info.channels, info.frames) == \
            (fmt, subtype, SR, 2, res.frames)
    n, sr, ch, b, _x = _read_wav_pcm(str(tmp_path / "o_WAV_16.wav"))
    assert (sr, ch, b) == (SR, 2, 16)
    # R1-F: another rate, MP3/OGG/Opus and normalisation are exported now (dkpas_tests/test_r1_export.py); what the
    # formats cannot carry is refused before anything is written
    for spec in (RenderSpec(sample_rate=SR, channels=2, format="FLAC", bit_depth=32),
                 RenderSpec(sample_rate=96000, channels=2, format="MP3"),
                 RenderSpec(sample_rate=44100, channels=2, format="OPUS")):
        target = tmp_path / "refused.wav"
        with pytest.raises(ControllerError) as e:
            c.export(str(target), spec)
        assert e.value.code == "unsupported" and not target.exists()


def test_failure_and_cancel_keep_previous_file(tmp_path, monkeypatch):
    from dkpas.application import render_service as RS
    c, _ = _impulse_project(tmp_path, tail=0.0)
    dest = tmp_path / "keep.wav"
    dest.write_bytes(b"previous export")
    real = RS._native_blocks

    def broken(*a, **k):
        for i, block in enumerate(real(*a, **k)):
            if i == 5:
                raise RuntimeError("engine fault")
            yield block
    monkeypatch.setattr(RS, "_native_blocks", broken)
    with pytest.raises(ControllerError) as e:
        c.export(str(dest))
    assert e.value.code == "failed" and dest.read_bytes() == b"previous export"
    monkeypatch.undo()
    cancel = threading.Event()
    with pytest.raises(ControllerError) as e:
        c.export(str(dest), cancel=cancel, progress=lambda p: cancel.set())
    assert e.value.code == "cancelled" and dest.read_bytes() == b"previous export"
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.endswith(".part")) == []


def test_export_reflects_the_current_revision(tmp_path):
    c, _ = _impulse_project(tmp_path, tail=0.0)
    a = c.export(str(tmp_path / "a.wav"))
    rev = c.set_gain("t1", -6.0)
    b = c.export(str(tmp_path / "b.wav"))
    assert b.revision == rev and a.revision < rev
    pa = np.abs(_read_wav_pcm(a.path)[4][int(12.5 * SR), 0])          # the impulse on track t1
    pb = np.abs(_read_wav_pcm(b.path)[4][int(12.5 * SR), 0])
    assert abs(pb / pa - 10 ** (-6 / 20)) < 0.01


def test_native_matches_python_reference(tmp_path):
    c, _ = _impulse_project(tmp_path, tail=0.0)
    spec = RenderSpec(sample_rate=SR, channels=2, bit_depth=32, format="WAV", tail_seconds=0.0)
    import soundfile as sf
    n = c.export(str(tmp_path / "n.wav"), spec)
    o = c.export(str(tmp_path / "o.wav"), spec, engine="oracle")
    assert (n.engine, o.engine) == ("native", "oracle") and n.frames == o.frames
    xn, _ = sf.read(n.path, dtype="float32")
    xo, _ = sf.read(o.path, dtype="float32")
    assert np.max(np.abs(xn - xo)) <= 1e-5


def test_cli_render_uses_the_same_service(tmp_path):
    c, bundle = _impulse_project(tmp_path, tail=1.0)
    a = c.export(str(tmp_path / "gui.wav"))
    out = str(tmp_path / "cli.wav")
    env = dict(os.environ, PYTHONPATH=MODULE_ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-m", "dkpas.cli.main", "render", "--project", bundle, "--output", out,
                        "--tail", "1.0", "--json"], capture_output=True, text=True, env=env, timeout=300)
    assert r.returncode == 0, r.stderr
    assert hashlib.sha256(open(out, "rb").read()).hexdigest() == a.sha256


@pytest.fixture(scope="module")
def qapp_d5():
    from PySide6 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)


def test_as7_04_gui_export_15s_plus_tail(qapp_d5, tmp_path, monkeypatch):
    """The original AS7-04 criterion: a 15 s project with a 2 s tail exports 17 s through the GUI action."""
    from PySide6 import QtWidgets
    from dkpas.gui import MainWindow
    bundle = str(tmp_path / "p15.dkpas")
    os.makedirs(bundle)
    sig = (0.2 * np.sin(2 * np.pi * 220 * np.arange(15 * SR) / SR)).astype(np.float32)
    a = _asset(bundle, "assets/s/long.wav", sig, "a1")
    s = Session(id="p15", name="P15", sample_rate=SR,
                tempo_map=TempoMap(960, [TempoEvent(0, 120.0, TimeSignature(4, 4))]),
                render_spec=RenderSpec(sample_rate=SR, channels=2, tail_seconds=2.0))
    s.tracks = [Track(id="master", name="M", kind=TRACK_MASTER), Track(id="t1", name="A", kind=TRACK_AUDIO)]
    s.assets, s.takes = [a], [Take(id="k", asset_id="a1", start_frame=0, length_frames=15 * SR)]
    s.clips = [Clip(id="c", track_id="t1", start_tick=0, length_ticks=15 * SR, timebase="sample", kind="audio",
                    take_id="k")]
    save_session(bundle, s, overwrite=True)
    w = MainWindow()
    assert w.open_project_path(bundle)
    out = str(tmp_path / "gui15.wav")
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a, **k: (out, ""))
    w._export()                                                  # the Export WAV action
    n, sr, ch, bits, x = _read_wav_pcm(out)
    assert n == 17 * SR and sr == SR
    assert np.sqrt(np.mean(x[14 * SR:15 * SR, 0] ** 2)) > 0.09   # last second there (0.2/sqrt2 * 0.707, FIX-08)
    assert np.abs(x[15 * SR + 10:, 0]).max() < 1e-6               # the tail is silent (no FX)
    w._ctrl.shutdown()
    w.deleteLater()
