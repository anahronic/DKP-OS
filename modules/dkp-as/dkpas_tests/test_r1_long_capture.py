# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AT-08 / AS3-07 / AS4-09 / AS7-12: 30-minute synthetic recording through the product path, on request
(``DKPAS_LONG_CAPTURE_MINUTES``, 30 for the criterion). The project's armed track records the test device fakeA
(a 440 Hz sine on its own real-time clock — no sound card) with ``StudioController.start_recording``; the take is
stopped once the engine has captured the target (48 kHz × 60 × minutes = 86,400,000 frames per channel for 30 min)
and committed as a clip.

Checked on the committed take: the frame count of the file header equals the capture counter and covers the
target, nothing dropped, the file size is exactly header + frames; continuity of every sample — a pure sine
satisfies y[n+1] = 2 cos(w) y[n] - y[n-1], so a missing, repeated or shifted block anywhere in the file is a spike
of the residual far above the 24-bit quantisation; memory of the process sampled every 10 s does not grow by more
than 10 % after the first minute. The report goes to docs/acceptance/evidence/synthetic_capture_<minutes>min.json."""
import json
import math
import os
import platform
import time

import numpy as np
import pytest

from dkpas.native_bridge import is_available

MINUTES = float(os.environ.get("DKPAS_LONG_CAPTURE_MINUTES", "0") or 0)
MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(MODULE))
pytestmark = pytest.mark.skipif(MINUTES <= 0 or not is_available(),
                                reason="PLATFORM: long synthetic capture on request (DKPAS_LONG_CAPTURE_MINUTES)")
SR = 48000


def _continuity(path, freq=440.0, chunk=1 << 20):
    """Max residual of the sine recurrence over the whole file, its sample, and the signal amplitude."""
    import soundfile as sf
    w = 2 * math.pi * freq / SR
    k = 2 * math.cos(w)
    worst, at, amp, prev = 0.0, -1, 0.0, None
    pos = 0
    with sf.SoundFile(path) as f:
        while True:
            y = f.read(chunk, dtype="float64", always_2d=True)
            if not len(y):
                break
            x = y[:, 0]
            if prev is not None:
                x = np.concatenate([prev, x])
                base = pos - 2
            else:
                base = pos
            amp = max(amp, float(np.max(np.abs(x))))
            if len(x) >= 3:
                r = np.abs(x[2:] - k * x[1:-1] + x[:-2])
                i = int(np.argmax(r))
                if r[i] > worst:
                    worst, at = float(r[i]), base + i + 2
            prev = x[-2:]
            pos += len(y)
    return worst, at, amp, pos


def test_thirty_minute_synthetic_capture_is_exact_and_continuous(tmp_path, monkeypatch):
    import psutil
    from dkpas.application import StudioController
    from dkpas.application import project_ops as ops
    from dkpas.application.studio_controller import DEV_DUPLEX, DeviceConfig
    monkeypatch.setenv("DKP_MODULE_STATE", str(tmp_path / "state"))
    target = int(round(MINUTES * 60 * SR))
    me = psutil.Process()
    c = StudioController()
    rows = []
    try:
        bundle = str(tmp_path / "cap.dkpas")
        ops.new_project(c, bundle, "Long capture")
        tid = ops.add_track(c, "audio")["track_id"]
        c.save_project()
        c.set_record_armed(tid, True)
        t0 = time.monotonic()
        c.start_recording(None, DeviceConfig.test("fakeA", mode=DEV_DUPLEX))
        eng = c._engine
        while True:
            _start, frames, dropped, _ch = eng.capture_info()
            if frames >= target:
                break
            if not rows or time.monotonic() - t0 >= rows[-1]["t"] + 10:
                rows.append({"t": round(time.monotonic() - t0, 1), "frames": int(frames), "dropped": int(dropped),
                             "rss_mb": round(me.memory_info().rss / 2 ** 20, 1)})
            time.sleep(0.05)
        res = c.stop_recording()
        elapsed = time.monotonic() - t0
        c.save_project()
    finally:
        c.shutdown()
    path = res["path"]
    worst, at, amp, file_frames = _continuity(path)
    import soundfile as sf
    info = sf.info(path)
    after = [r["rss_mb"] for r in rows if r["t"] >= 60] or [r["rss_mb"] for r in rows]
    k = max(1, len(after) // 10)
    growth = 100 * (np.mean(after[-k:]) - np.mean(after[:k])) / np.mean(after[:k])
    report = {"criterion": "AT-08 / AS3-07 / AS4-09 / AS7-12", "minutes": MINUTES, "platform": platform.platform(),
              "device": "fakeA (test device, real-time clock, 440 Hz)", "target_frames": target,
              "recorded_frames": int(res["frames"]), "file_frames": int(file_frames), "header_frames": int(info.frames),
              "dropped": int(res["dropped"]), "file_bytes": os.path.getsize(path),
              "elapsed_s": round(elapsed, 1), "frames_per_second": round(res["frames"] / elapsed, 1),
              "continuity_max_residual": worst, "continuity_worst_sample": at, "amplitude": round(amp, 4),
              "rss_growth_after_1min_pct": round(float(growth), 2), "samples": rows[:: max(1, len(rows) // 60)]}
    out = os.path.join(REPO, "docs", "acceptance", "evidence", f"synthetic_capture_{int(MINUTES)}min.json")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(json.dumps({k: v for k, v in report.items() if k != "samples"}, indent=1))
    assert res["frames"] >= target and res["dropped"] == 0
    assert file_frames == info.frames == res["frames"]
    assert os.path.getsize(path) == 44 + res["frames"] * 2 * 3
    assert amp > 0.01 and worst < 1e-4, (worst, at)            # 24-bit quantisation ~1e-7; a gap is ~amplitude
    assert growth < 10.0, growth
