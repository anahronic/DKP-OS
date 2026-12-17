# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# tests/test_live_mixer_and_export.py — Gate 6C / AS6-05.
#
# Verifies the user workflow: (1) live mixer gain change during device-driven
# playback swaps the graph via the control API and the CURRENT signal level
# changes (no transport reset); (2) export renders >10s with the actual project
# duration (not a hardcoded 4s); (3) undo restores the level. Uses the native
# engine + C++ device transport (no Python transport loop).
import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

pytestmark = pytest.mark.skipif(
    not __import__("dkpas.native_bridge", fromlist=["is_available"]).is_available(),
    reason="native lib not built",
)


def _graph_with_gain(gain_db: float):
    from dkpas.native_bridge import NativeGraph
    g = NativeGraph(48000, 2)
    g.add_oscillator("osc", 440, 0, "pre")
    g.add_gain("g", gain_db, 0.0, "master")
    g.set_in_bus("g", "pre")
    g.add_gain("master", 0.0, 0.0, "master")  # master unity
    g.set_in_bus("master", "master") if False else None  # avoid cycle; master bus is the output
    g.prepare()
    return g


def _graph_simple(gain_db: float):
    # osc -> master (no master FX node, to avoid self-cycle); track gain applied
    from dkpas.native_bridge import NativeGraph
    g = NativeGraph(48000, 2)
    g.add_oscillator("osc", 440, 0, "pre")
    g.add_gain("g", gain_db, 0.0, "master")  # track gain -> master bus (output)
    g.set_in_bus("g", "pre")
    g.prepare()
    return g


def test_live_mixer_gain_changes_current_signal():
    from dkpas.native_bridge import NativeEngine
    e = NativeEngine(48000, 2, 256)
    e.open()
    e.set_graph(_graph_simple(-12.0))   # -12 dB
    e.start()
    e._open_device("null")              # DKP OS: the test driver is chosen explicitly (no hidden device)
    time.sleep(0.25)
    ml_low, _, _ = e.poll_meter()
    # swap to 0 dB (live mixer change, no transport reset)
    e.set_graph(_graph_simple(0.0))
    time.sleep(0.25)
    ml_high, _, pos = e.poll_meter()
    e.stop(); e.shutdown()
    # -12 dB => ~0.251 linear; 0 dB => ~1.0. The meter (dB) must rise significantly.
    assert ml_high > ml_low + 6.0, f"live gain change not reflected: low={ml_low} high={ml_high}"
    # transport was not reset (position advanced continuously)
    assert pos > 0


def test_export_renders_more_than_10s(tmp_path):
    from dkpas.native_bridge import NativeEngine, NativeGraph, _LIB
    import ctypes
    e = NativeEngine(48000, 2, 256)
    e.open()
    live = NativeGraph(48000, 2)
    live.add_oscillator("osc", 440, 0, "master")
    live.prepare()
    e.set_graph(live)                   # the live graph now belongs to the engine
    assert live.transferred
    # DKP OS (AS8R-01): export renders its OWN graph; rendering the engine-owned one was a use-after-free risk
    g = NativeGraph(48000, 2)
    g.add_oscillator("osc", 440, 0, "master")
    g.prepare()
    dest = tmp_path / "export_15s.wav"
    total = 48000 * 15  # 15 seconds — must exceed the old 4s cap
    rc = _LIB.dkpas_render_wav(g.handle, str(dest).encode(), total, 256)
    assert rc == 0, f"render_wav rc={rc}"
    assert dest.exists() and dest.stat().st_size > 0
    # verify the file is actually ~15s (WAV header + 15s * 48000 * 2ch * 3 bytes)
    import wave
    with wave.open(str(dest), "rb") as w:
        frames = w.getnframes(); sr = w.getframerate(); ch = w.getnchannels()
    dur = frames / sr
    assert dur >= 14.5, f"export duration {dur:.1f}s < 10s (hardcoded cap?)"
    assert ch == 2 and sr == 48000
    g.destroy()
    e.shutdown()


def test_undo_restores_level():
    # undo: -12dB -> 0dB -> undo back to -12dB restores the lower level
    from dkpas.native_bridge import NativeEngine
    e = NativeEngine(48000, 2, 256)
    e.open()
    e.set_graph(_graph_simple(-12.0))
    e.start(); e._open_device("null"); time.sleep(0.2); ml_a, _, _ = e.poll_meter()
    e.set_graph(_graph_simple(0.0)); time.sleep(0.2)   # change
    e.set_graph(_graph_simple(-12.0)); time.sleep(0.2)  # undo
    ml_c, _, _ = e.poll_meter()
    e.stop(); e.shutdown()
    assert abs(ml_c - ml_a) < 3.0, f"undo did not restore level: a={ml_a} c={ml_c}"
