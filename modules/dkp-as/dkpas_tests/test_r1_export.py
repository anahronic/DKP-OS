# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage F (AT-24, AS8R-05, D12): final export — sample-rate conversion with a measured specification, loudness
normalisation that never clips, TPDF dither only for integer formats, lossy codecs (Vorbis, Opus, MP3), stems whose
sum equals the mix, and the render log (loudness, true peak, LRA, DC, clipping, intersample overs, phase
correlation, crest factor). Expected values come from the signals, not from the exporter."""
import hashlib
import json
import math

import numpy as np
import pytest
import soundfile as sf

from dkpas.application import StudioController
from dkpas.application.studio_controller import ControllerError
from dkpas.domain.model import (Asset, Clip, RenderSpec, Route, Session, Take, Track, TRACK_AUDIO, TRACK_AUX,
                                TRACK_MASTER)
from dkpas.formats import AudioData
from dkpas.mastering.loudness import measure_loudness
from dkpas.mastering.resample import StreamResampler, spec as rs_spec
from dkpas.native_bridge import is_available

from .r1_util import tone_amp

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")
SR = 48000


class Proj:
    def __init__(self):
        self.s = Session(id="ex", name="Export", sample_rate=SR,
                         render_spec=RenderSpec(sample_rate=SR, channels=2, tail_seconds=0.0))
        self.s.tracks = [Track(id="master", name="M", kind=TRACK_MASTER)]
        self.mem = {}

    def track(self, tid, kind=TRACK_AUDIO, **kw):
        self.s.tracks.append(Track(id=tid, name=tid, kind=kind, **kw))

    def clip(self, tid, sig, at=0):
        aid = f"a{len(self.mem)}"
        sig = np.atleast_2d(np.asarray(sig, np.float32))
        self.mem[aid] = AudioData(sig, SR, sig.shape[0], sig.shape[1])
        self.s.assets.append(Asset(id=aid, kind="audio", name=aid, rel_path=f"assets/{aid}.wav",
                                   sha256=hashlib.sha256(aid.encode()).hexdigest(), size_bytes=1, sample_rate=SR,
                                   channels=sig.shape[0], frames=sig.shape[1]))
        self.s.takes.append(Take(id=f"k{aid}", asset_id=aid, start_frame=0, length_frames=sig.shape[1]))
        self.s.clips.append(Clip(id=f"c{aid}", track_id=tid, start_tick=at, length_ticks=sig.shape[1],
                                 timebase="sample", kind="audio", take_id=f"k{aid}"))

    def ctrl(self):
        return StudioController(session=self.s, asset_loader=lambda a: self.mem[a.id])


def sine(f, n, a=0.5, sr=SR):
    return (a * np.sin(2 * np.pi * f * np.arange(n) / sr)).astype(np.float32)


def read(path):
    x, sr = sf.read(path, dtype="float64", always_2d=True)
    return x, sr


@pytest.mark.parametrize("src,dst", [(48000, 44100), (44100, 48000), (48000, 96000), (96000, 48000)])
def test_resampler_specification_passband_stopband(src, dst):
    s = rs_spec(src, dst)
    assert s["passband_ripple_db"] <= 0.001 and s["stopband_attenuation_db"] >= 100.0, s
    assert s["latency_frames"] == 0


def test_resampler_is_aligned_block_independent_and_keeps_tones():
    n = 48000
    x = np.stack([sine(1000, n), sine(3000, n, 0.25)], axis=1)
    outs = []
    for step in (64, 1000, 48000):
        rs = StreamResampler(48000, 44100, 2)
        y = [rs.process(x[i:i + step]) for i in range(0, n, step)] + [rs.flush()]
        outs.append(np.concatenate(y))
    assert all(o.shape == (44100, 2) for o in outs)
    assert np.max(np.abs(outs[0] - outs[1])) < 1e-9 and np.max(np.abs(outs[0] - outs[2])) < 1e-9
    y = outs[0][2000:-2000, 0]
    t = (np.arange(len(y)) + 2000) / 44100
    ideal = 0.5 * np.sin(2 * np.pi * 1000 * t)                     # same phase: no latency, no drift
    assert np.max(np.abs(y - ideal)) < 1e-4
    assert abs(tone_amp(outs[0][2000:-2000, 1], 3000, 44100) - 0.25) < 1e-4


def test_export_at_another_rate_writes_the_converted_signal_and_logs_the_filter(tmp_path):
    p = Proj()
    p.track("a")
    p.clip("a", np.vstack([sine(997, SR * 2), sine(997, SR * 2)]))
    c = p.ctrl()
    res = c.export(str(tmp_path / "o.wav"), RenderSpec(sample_rate=44100, channels=2, bit_depth=0, tail_seconds=0.0))
    x, sr = read(res.path)
    assert sr == 44100 and x.shape[0] == res.frames == 88200
    law = math.cos(math.pi / 4)
    assert abs(tone_amp(x[4410:-4410, 0], 997, 44100) - 0.5 * law) < 2e-4
    rep = json.load(open(res.report_path, encoding="utf-8"))
    assert rep["sample_rate_conversion"]["stopband_attenuation_db"] >= 100 and rep["frames"] == 88200
    c.shutdown()


def test_normalisation_reaches_the_target_or_stops_at_the_ceiling_without_clipping(tmp_path):
    p = Proj()
    p.track("a", gain_db=3.0103)
    p.clip("a", np.vstack([sine(1000, SR * 6, 0.1), sine(1000, SR * 6, 0.1)]))
    c = p.ctrl()
    res = c.export(str(tmp_path / "n.wav"), RenderSpec(sample_rate=SR, channels=2, bit_depth=0, tail_seconds=0.0,
                                                       normalize_to_lufs=-16.0, ceiling_db=-1.0))
    x, _ = read(res.path)
    m = measure_loudness(x.T, SR)
    assert abs(m.integrated_lufs + 16.0) <= 0.1 and not res.report["normalization"]["limited_by_ceiling"]
    # a transient far above the loudness: the gain stops where the true peak meets the ceiling
    p2 = Proj()
    p2.track("a", gain_db=3.0103)
    sig = sine(1000, SR * 6, 0.02)
    sig[SR * 3:SR * 3 + 480] = sine(3000, 480, 0.9)
    p2.clip("a", np.vstack([sig, sig]))
    c2 = p2.ctrl()
    res2 = c2.export(str(tmp_path / "n2.wav"), RenderSpec(sample_rate=SR, channels=2, bit_depth=0, tail_seconds=0.0,
                                                         normalize_to_lufs=-10.0, ceiling_db=-1.0))
    y, _ = read(res2.path)
    m2 = measure_loudness(y.T, SR)
    nrm = res2.report["normalization"]
    assert nrm["limited_by_ceiling"] and nrm["warning"]
    assert m2.true_peak_dbtp <= -1.0 + 0.05 and m2.integrated_lufs < -10.0
    assert res2.report["qc"]["clipped_samples"] == 0 and not res2.report["qc"]["intersample_over"]
    c.shutdown(); c2.shutdown()


def test_dither_only_for_integer_formats_reproducible_with_a_seed(tmp_path):
    p = Proj()
    p.track("a")
    p.clip("a", np.vstack([sine(440, SR, 0.001), sine(440, SR, 0.001)]))
    c = p.ctrl()
    spec = lambda seed, bits=16: RenderSpec(sample_rate=SR, channels=2, bit_depth=bits, tail_seconds=0.0,  # noqa
                                            dither="triangular", dither_seed=seed)
    a = c.export(str(tmp_path / "a.wav"), spec(1))
    b = c.export(str(tmp_path / "b.wav"), spec(1))
    d = c.export(str(tmp_path / "d.wav"), spec(2))
    assert a.sha256 == b.sha256 != d.sha256
    xa, _ = read(a.path)
    ref = np.vstack([sine(440, SR, 0.001)] * 2).T * math.cos(math.pi / 4)
    err = xa - ref
    lsb = 1.0 / 32768
    assert 0.3 * lsb < np.std(err) < 0.8 * lsb                   # TPDF +-1 LSB plus rounding: ~0.5 LSB rms
    f = c.export(str(tmp_path / "f.wav"), spec(1, bits=0))
    assert f.report["dither"] == {"mode": "off"}                    # no dither on float
    c.shutdown()


@pytest.mark.parametrize("fmt,rate", [("OGG", 48000), ("OPUS", 48000), ("MP3", 44100)])
def test_lossy_codecs_write_readable_files_at_the_level(tmp_path, fmt, rate):
    p = Proj()
    p.track("a", gain_db=3.0103)
    p.clip("a", np.vstack([sine(1000, SR * 3, 0.3), sine(1000, SR * 3, 0.3)]))
    c = p.ctrl()
    res = c.export(str(tmp_path / f"o.{fmt.lower()}"), RenderSpec(sample_rate=rate, channels=2, format=fmt,
                                                                   tail_seconds=0.0))
    x, sr = read(res.path)
    assert sr == rate and x.shape[1] == 2
    assert abs(x.shape[0] - res.frames) <= 4096                     # codec padding / delay (documented)
    mid = x[x.shape[0] // 3: 2 * x.shape[0] // 3, 0]
    assert abs(20 * math.log10(tone_amp(mid, 1000, rate) / 0.3)) < 0.5
    c.shutdown()


def test_impossible_codec_requests_are_refused_before_writing(tmp_path):
    p = Proj()
    p.track("a")
    p.clip("a", np.vstack([sine(1000, SR), sine(1000, SR)]))
    c = p.ctrl()
    for spec in (RenderSpec(sample_rate=96000, channels=2, format="MP3"),
                 RenderSpec(sample_rate=44100, channels=2, format="OPUS"),
                 RenderSpec(sample_rate=SR, channels=2, format="FLAC", bit_depth=32)):
        target = tmp_path / "no.out"
        with pytest.raises(ControllerError) as e:
            c.export(str(target), spec)
        assert e.value.code == "unsupported" and not target.exists()
    c.shutdown()


def test_stems_sum_to_the_mix_and_the_log_reports_qc(tmp_path):
    p = Proj()
    p.track("a", gain_db=-2.0, pan=-0.3)
    p.track("b", gain_db=-4.0, pan=0.5)
    p.track("ret", TRACK_AUX, gain_db=-1.0)
    p.s.routes.append(Route(id="s1", src_track_id="a", dst_track_id="ret", kind="post_fader", gain=0.5))
    p.s.track("master").gain_db = -6.0
    p.clip("a", np.vstack([sine(440, SR * 2, 0.4), sine(440, SR * 2, 0.4)]))
    p.clip("b", np.vstack([sine(660, SR * 2, 0.3), -sine(660, SR * 2, 0.3)]))
    c = p.ctrl()
    spec = RenderSpec(sample_rate=SR, channels=2, bit_depth=0, tail_seconds=0.0)
    mix, _ = read(c.export(str(tmp_path / "mix.wav"), spec).path)
    out = c.export_stems(str(tmp_path / "stems"), spec)
    assert {s["track_id"] for s in out["manifest"]["stems"]} == {"a", "b", "ret"}
    total = sum(read(s["path"])[0] for s in out["stems"])
    g = 10 ** (-6 / 20)
    assert np.max(np.abs(total * g - mix)) < 1e-6                 # master input: sum x master fader = mix
    spec2 = RenderSpec(sample_rate=SR, channels=2, bit_depth=0, tail_seconds=0.0, stem_master_chain=True)
    out2 = c.export_stems(str(tmp_path / "stems2"), spec2)
    total2 = sum(read(s["path"])[0] for s in out2["stems"])
    assert np.max(np.abs(total2 - mix)) < 1e-6                     # through a linear master chain
    rep_b = json.load(open(str(tmp_path / "stems" / "b.wav") + ".render.json", encoding="utf-8"))
    assert rep_b["qc"]["phase_correlation"] < -0.99 or rep_b["qc"]["phase_correlation"] < 0   # L = -R before pan
    mixrep = json.load(open(str(tmp_path / "mix.wav") + ".render.json", encoding="utf-8"))
    for k in ("integrated_lufs", "true_peak_dbtp", "loudness_range_lu", "sample_peak_dbfs"):
        assert k in mixrep["loudness"]
    assert {"dc_offset", "clipped_samples", "intersample_over", "phase_correlation", "crest_factor_db"} <= \
        set(mixrep["qc"])
    c.shutdown()
