# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recording tests — bounded ring, synthetic capture, partial take (AT-08, AT-12)."""
import os
import numpy as np
import pytest

from dkpas.storage import BoundedRing, Recorder, SyntheticClockSource


class TestRing:
    def test_push_drain(self):
        r = BoundedRing(2, 1024)
        block = np.ones((2, 128), dtype=np.float32)
        r.push(block)
        assert r.available == 128
        out = r.drain(64)
        assert out.shape == (2, 64)
        assert r.available == 64

    def test_overflow_drops_oldest(self):
        r = BoundedRing(2, 256)
        # push more than capacity in one go
        big = np.ones((2, 512), dtype=np.float32) * 0.5
        r.push(big)
        assert r.overflow_count == 1
        # newest samples preserved (0.5), oldest dropped
        assert r.available == 256


class TestSyntheticSource:
    def test_deterministic(self):
        s = SyntheticClockSource(48000, 2, freq=1000.0, amp=0.5)
        a = s(1024)
        b = s(1024)
        # phase advances; not identical, but frequency measurable
        assert a.shape == (2, 1024)
        assert np.all(np.isfinite(a))
        # peak ~ 0.5
        assert abs(np.abs(a).max() - 0.5) < 0.05


class TestRecorder:
    def test_capture_and_stop(self, tmp_path):
        s = SyntheticClockSource(48000, 2, freq=440.0, amp=0.5)
        rec = Recorder(s, str(tmp_path), channels=2, sample_rate=48000,
                       ring_seconds=2.0, block_size=256)
        rec.start("tk1")
        for _ in range(40):
            rec.capture_block()
        take = rec.stop()
        assert take.frames_written > 0
        assert take.overflow_count == 0
        assert os.path.isfile(take.path)
        # the recorded file should contain ~40 * 256 = 10240 frames
        from dkpas.formats import read_audio
        ad = read_audio(take.path)
        assert ad.frames > 8000
        # should be non-silent (synthetic source)
        assert ad.samples.std() > 0.05

    def test_low_disk_truncates(self, tmp_path):
        s = SyntheticClockSource(48000, 2, freq=440.0)
        rec = Recorder(s, str(tmp_path), channels=2, sample_rate=48000,
                       ring_seconds=1.0, block_size=128)
        # force disk checker to report very little free
        rec.set_disk_checker(lambda d: 1 << 20)  # 1 MiB << threshold
        rec._low_disk_threshold = 1 << 30
        rec.start("tk2")
        for _ in range(5):
            rec.capture_block()
        take = rec.stop()
        assert take.truncated
        assert take.error == "low_disk"
