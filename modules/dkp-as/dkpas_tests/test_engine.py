# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Engine tests — mix, transport, PDC, save/reopen determinism (AT-02, AT-09, AT-10, AT-04)."""
import os
import math
import numpy as np
import pytest

from dkpas.domain.model import (
    Session, Track, Clip, Take, Asset, TempoMap, TempoEvent, TimeSignature,
    RenderSpec, DeviceState, TRACK_AUDIO, TRACK_INSTRUMENT, TRACK_MASTER,
    TRACK_MIDI, ASSET_KIND_AUDIO, ASSET_KIND_MIDI,
)
from dkpas.formats import AudioData, write_audio, read_audio, save_session, load_session
from dkpas.engine import CompiledGraph, RenderEngine, NullAudioBackend, RTCounter
from dkpas.dsp import osc_sine
from dkpas.util import sha256_file

SR = 48000


def _sine_asset(path, freq, amp=0.5, dur=2.0):
    n = int(dur * SR)
    x = amp * np.sin(2 * np.pi * freq * np.arange(n) / SR)
    ad = AudioData(samples=np.stack([x, x], axis=0).astype(np.float32),
                   sample_rate=SR, channels=2, frames=n, format="WAV")
    write_audio(path, ad, bit_depth=24, format="WAV", overwrite=True)
    return ad


class TestRTCounter:
    def test_records_no_alloc_in_strict_off(self):
        rt = RTCounter(strict=False)
        rt.enable()
        # allocating a small array does not raise when strict=False
        a = np.zeros(8)
        rt.record_alloc()
        assert rt.alloc_count >= 1

    def test_strict_raises(self):
        rt = RTCounter(strict=True)
        rt.enable()
        with pytest.raises(RuntimeError):
            rt.record_alloc()


class TestNullBackend:
    def test_silence(self):
        b = NullAudioBackend(SR, 2, 128)
        b.open()
        x = b.read_input(128)
        assert x.shape == (2, 128)
        assert np.all(x == 0)
        b.write_output(x)
        b.close()


class TestMix:
    def test_two_sine_mix_sum(self, tmp_path):
        # two audio tracks with different sines; master sums them
        a1 = _sine_asset(str(tmp_path / "a1.wav"), 440, amp=0.3)
        a2 = _sine_asset(str(tmp_path / "a2.wav"), 1000, amp=0.3)
        sess = Session(id="mix1", name="Mix", sample_rate=SR,
                       tempo_map=TempoMap(960, [TempoEvent(0, 120.0)]),
                       render_spec=RenderSpec(sample_rate=SR, tail_seconds=0.0))
        sess.tracks = [
            Track(id="t1", name="A", kind=TRACK_AUDIO, gain_db=0.0),
            Track(id="t2", name="B", kind=TRACK_AUDIO, gain_db=0.0),
            Track(id="m", name="Master", kind=TRACK_MASTER, gain_db=0.0),
        ]
        sess.assets = [
            Asset(id="a1", kind=ASSET_KIND_AUDIO, name="a1.wav", rel_path="x", sha256="0"*64, size_bytes=10,
                  sample_rate=SR, channels=2, frames=a1.frames),
            Asset(id="a2", kind=ASSET_KIND_AUDIO, name="a2.wav", rel_path="x", sha256="0"*64, size_bytes=10,
                  sample_rate=SR, channels=2, frames=a2.frames),
        ]
        sess.takes = [Take(id="tk1", asset_id="a1", start_frame=0, length_frames=a1.frames),
                      Take(id="tk2", asset_id="a2", start_frame=0, length_frames=a2.frames)]
        # clips starting at tick 0, length 2s = 1920 ticks @120bpm
        sess.clips = [
            Clip(id="c1", track_id="t1", start_tick=0, length_ticks=1920, kind="audio", take_id="tk1"),
            Clip(id="c2", track_id="t2", start_tick=0, length_ticks=1920, kind="audio", take_id="tk2"),
        ]
        def loader(asset):
            ap = str(tmp_path / asset.name)
            return read_audio(ap)
        graph = CompiledGraph(sess, loader, block_size=1024)
        engine = RenderEngine(graph, sess.render_spec, block_size=1024)
        out = engine.render()
        # expected: sum of two sines (0.3 + 0.3 = 0.6 peak)
        # check finite and roughly the sum
        assert np.all(np.isfinite(out.samples))
        # peak should be around 0.6 (constructive) but the two sines rarely align perfectly
        # use RMS: combined RMS^2 ~ rms1^2 + rms2^2
        rms_comb = float(np.sqrt(np.mean(out.samples ** 2)))
        rms1 = float(np.sqrt(np.mean(a1.samples ** 2)))
        rms2 = float(np.sqrt(np.mean(a2.samples ** 2)))
        # v0.2.0: constant-power pan law applied at center (cos(45)=0.707 per side)
        expected_rms = math.sqrt(rms1 ** 2 + rms2 ** 2) * math.cos(math.pi/4)
        assert abs(rms_comb - expected_rms) / expected_rms < 0.15, \
            f"mix RMS {rms_comb:.4f} vs expected {expected_rms:.4f}"

    def test_absolute_error_linear_graph(self, tmp_path):
        # AT-02: a single sine through a unity-gain graph -> abs error <= 1e-5
        a1 = _sine_asset(str(tmp_path / "a.wav"), 440, amp=0.5, dur=1.0)
        sess = Session(id="lin", name="L", sample_rate=SR,
                       tempo_map=TempoMap(960, [TempoEvent(0, 120.0)]),
                       render_spec=RenderSpec(sample_rate=SR, tail_seconds=0.0))
        sess.tracks = [
            Track(id="t1", name="A", kind=TRACK_AUDIO, gain_db=0.0),
            Track(id="m", name="Master", kind=TRACK_MASTER, gain_db=0.0),
        ]
        sess.assets = [Asset(id="a1", kind=ASSET_KIND_AUDIO, name="a.wav",
                             rel_path="assets/a1/a.wav",
                             sha256="0"*64, size_bytes=10, sample_rate=SR, channels=2, frames=a1.frames)]
        sess.takes = [Take(id="tk", asset_id="a1", start_frame=0, length_frames=a1.frames)]
        sess.clips = [Clip(id="c", track_id="t1", start_tick=0, length_ticks=960, kind="audio", take_id="tk")]
        def loader(asset):
            return read_audio(str(tmp_path / asset.name))
        graph = CompiledGraph(sess, loader, block_size=1024)
        engine = RenderEngine(graph, sess.render_spec, block_size=1024)
        out = engine.render()
        # v0.2.0: constant-power pan law at center (0.707 per side); AT-02 abs error <= 1e-5
        clip_n = min(24000, out.frames)
        src = a1.samples[:, :clip_n] * math.cos(math.pi/4)
        diff = np.max(np.abs(out.samples[:, :clip_n] - src))
        assert diff < 1e-5, f"linear graph abs error {diff}"
        # silence floor on the tail
        assert np.all(np.isfinite(out.samples))


class TestSaveReopenDeterminism:
    def test_reopen_reproducible_render(self, tmp_path):
        a1 = _sine_asset(str(tmp_path / "a.wav"), 440, amp=0.5, dur=1.0)
        sess = Session(id="det", name="D", sample_rate=SR,
                       tempo_map=TempoMap(960, [TempoEvent(0, 120.0)]),
                       render_spec=RenderSpec(sample_rate=SR, tail_seconds=0.0))
        sess.tracks = [
            Track(id="t1", name="A", kind=TRACK_AUDIO, gain_db=0.0),
            Track(id="m", name="Master", kind=TRACK_MASTER, gain_db=0.0),
        ]
        sess.assets = [Asset(id="a1", kind=ASSET_KIND_AUDIO, name="a.wav",
                             rel_path="assets/a1/a.wav",
                             sha256="0"*64, size_bytes=10, sample_rate=SR, channels=2, frames=a1.frames)]
        sess.takes = [Take(id="tk", asset_id="a1", start_frame=0, length_frames=a1.frames)]
        sess.clips = [Clip(id="c", track_id="t1", start_tick=0, length_ticks=960, kind="audio", take_id="tk")]
        bundle = str(tmp_path / "det.dkpas")
        os.makedirs(bundle, exist_ok=True)
        from dkpas.formats import import_asset
        import_asset(bundle, str(tmp_path / "a.wav"), "a1", "a.wav")
        sess.assets[0].sha256 = sha256_file(os.path.join(bundle, "assets/a1/a.wav"))
        sess.revision = 1
        save_session(bundle, sess)
        sess2, _ = load_session(bundle)
        def loader(asset):
            return read_audio(os.path.join(bundle, asset.rel_path))
        g1 = CompiledGraph(sess, loader, block_size=1024)
        g2 = CompiledGraph(sess2, loader, block_size=1024)
        r1 = RenderEngine(g1, sess.render_spec).render()
        r2 = RenderEngine(g2, sess2.render_spec).render()
        # determinism: max abs diff <= 1e-6
        diff = np.max(np.abs(r1.samples - r2.samples))
        assert diff < 1e-6, f"reopen determinism diff {diff}"


class TestTransport:
    def test_loop_wraparound(self):
        tempo = TempoMap(960, [TempoEvent(0, 120.0)])
        from dkpas.engine import Transport
        t = Transport(SR, tempo)
        t.loop_start = 0
        t.loop_end = 48000  # 1s
        t.position_samples = 47999
        t.advance(4)
        # wrapped: 47999 + 4 = 48003 -> 48003 - 48000 = 3
        assert t.position_samples == 3

    def test_seek_clamps_negative(self):
        from dkpas.engine import Transport
        t = Transport(SR, TempoMap())
        t.seek(-100)
        assert t.position_samples == 0


class TestPDC:
    def test_delay_plugin_latency(self, tmp_path):
        # AT-09: a test delay plugin reports its latency
        from dkpas.plugins import TestPluginDelay
        fx = TestPluginDelay(SR, 2)
        fx.set_param("delay_samples", 256)
        fx.prepare(1024)
        assert fx.latency_samples() == 256
        # impulse in -> impulse out 256 samples later
        x = np.zeros((2, 2048), dtype=np.float32)
        x[:, 0] = 1.0
        y = fx.process(x)
        peak = int(np.argmax(np.abs(y[0])))
        assert abs(peak - 256) <= 1
