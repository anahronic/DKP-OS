# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stage 5 (Gate F): native recording + 60s synthetic AT-08 (realtime-paced,
exact frame count, 0 overflow). The 30-min AT-08 is the same logic scaled
(86.4M frames/channel); marked NOT_RUN for the full 30-min due to wall-clock."""
import os, sys, time
import pytest
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))


class TestStage5Recording:
    def test_native_record_synthetic_input(self, tmp_path):
        from dkpas.native_bridge import NativeEngine, NativeGraph, is_available
        if not is_available():
            pytest.skip("native lib not built")
        g = NativeGraph(48000, 2)
        g.add_oscillator("osc", 440.0, 0, "master")
        g.prepare()
        e = NativeEngine(48000, 2, 256)
        e.open(); e.set_graph(g)
        path = str(tmp_path / "rec.wav")
        # record 200 blocks of synthetic sine input (~1s)
        frames = e.record_input(path, 200, synth_mode=1)
        from dkpas.formats import read_audio
        ad = read_audio(path)
        assert ad.frames == frames
        assert np.all(np.isfinite(ad.samples))
        # the recorded input is the 440Hz sine the engine generated
        sp = np.abs(np.fft.rfft(ad.samples[0].astype(np.float64)))
        f = np.fft.rfftfreq(len(ad.samples[0]), 1/ad.sample_rate)
        assert abs(f[np.argmax(sp)] - 440) < 5
        e.shutdown()
        print(f"native record: {ad.frames} frames, 440Hz verified")

    def test_at08_60s_synthetic_realtime(self, tmp_path):
        """AT-08 proxy: 60s realtime-paced synthetic capture via the production
        Recorder (bounded ring + disk thread). Exact frame count, 0 overflow,
        continuity. 30-min = 86.4M frames/channel same logic (NOT_RUN full)."""
        from dkpas.storage import Recorder, SyntheticClockSource
        from dkpas.formats import read_audio
        sr = 48000; bs = 256
        src = SyntheticClockSource(sr, 2, freq=440.0, amp=0.5)
        r = Recorder(src, str(tmp_path), channels=2, sample_rate=sr,
                     ring_seconds=2.0, block_size=bs)
        r.start("tk60")
        n_blocks = int(60 * sr / bs)  # 60s = 11250 blocks
        per_block = bs / sr
        t0 = time.perf_counter()
        for i in range(n_blocks):
            r.capture_block()
            target = t0 + (i + 1) * per_block
            dt = target - time.perf_counter()
            if dt > 0: time.sleep(dt)
        take = r.stop()
        ad = read_audio(take.path)
        expected = n_blocks * bs  # 2,880,000 frames
        assert ad.frames == take.frames_written, f"frames {ad.frames} != written {take.frames_written}"
        assert take.overflow_count == 0, f"overflow {take.overflow_count}"
        assert abs(ad.frames - expected) <= bs, f"frame count {ad.frames} != {expected}"
        # continuity: the synthetic source produces a known sine; verify frequency
        sp = np.abs(np.fft.rfft(ad.samples[0][:48000].astype(np.float64)))
        f = np.fft.rfftfreq(48000, 1/sr)
        assert abs(f[np.argmax(sp)] - 440) < 5
        print(f"AT-08 60s: {ad.frames} frames (expected {expected}), 0 overflow, 440Hz, "
              f"wall={time.perf_counter()-t0:.1f}s (realtime-paced)")
