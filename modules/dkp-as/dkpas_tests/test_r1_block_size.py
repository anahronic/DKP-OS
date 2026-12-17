# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AT-06 preparation: the engine block (and the device period asked of DKP OS) is chosen with the device — 128
frames at 48 kHz for the reference measurement — and the engine's real-time metrics (callback time percentiles,
blocks over their deadline, allocations and locks in the audio thread) are readable while it runs."""
import time

import pytest

from dkpas.application import StudioController
from dkpas.application import project_ops as ops
from dkpas.application.studio_controller import ControllerError, DeviceConfig
from dkpas.native_bridge import is_available

pytestmark = pytest.mark.skipif(not is_available(), reason="PLATFORM: native engine not built")


def test_the_block_size_is_chosen_with_the_device_and_the_metrics_follow(tmp_path):
    c = StudioController()
    try:
        ops.new_project(c, str(tmp_path / "b.dkpas"), "Block")
        assert c.engine_metrics()["running"] is False and c.block_size == 256
        with pytest.raises(ControllerError):
            c.set_block_size(100)                       # not a supported size
        assert c.set_block_size(128) == 128
        c.select_device(DeviceConfig.test("fakeA"))
        c.play(DeviceConfig.test("fakeA"))
        time.sleep(1.0)
        m = c.engine_metrics()
        assert m["running"] and m["block"] == 128 and abs(m["deadline_us"] - 2666.667) < 0.01
        assert m["callbacks"] > 200 and m["p99_us"] > 0 and m["alloc_count"] == 0 and m["lock_count"] == 0
        with pytest.raises(ControllerError) as e:
            c.set_block_size(256)                       # never under a playing engine
        assert e.value.code == "state"
        c.stop()
        assert c.set_block_size(256) == 256 and c.engine_metrics()["running"] is False
    finally:
        c.shutdown()
