# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Helpers for the R1 native tests: build a graph, render it offline through the engine, analyse the result."""
from __future__ import annotations

import numpy as np

from dkpas.native_bridge import AssetCache, NativeEngine, NativeGraph

SR = 48000


def render_graph(build, frames: int, sr: int = SR, ch: int = 2, block: int = 256, engine_hook=None) -> np.ndarray:
    """build(graph, assets) adds nodes; returns (frames, ch) float32 rendered by the engine's offline path."""
    assets = AssetCache()
    g = NativeGraph(sr, ch)
    try:
        build(g, assets)
        g.prepare()
        g.latency_frames = g.latency()
        eng = NativeEngine(sr, ch, block)
        try:
            eng.open()
            assert eng.set_graph(g) == 0
            if engine_hook:
                engine_hook(eng)
            out = []
            done = 0
            while done < frames:
                n = min(block, frames - done)
                out.append(eng.process_block(n).reshape(-1, ch).copy())
                done += n
            return np.concatenate(out)
        finally:
            eng.shutdown()
    finally:
        if not g.transferred:
            g.destroy()
        assets.clear()


def sine(freq: float, n: int, amp: float = 0.5, sr: int = SR) -> np.ndarray:
    return (amp * np.sin(2 * np.pi * freq * np.arange(n) / sr)).astype(np.float32)


def tone_amp(x: np.ndarray, freq: float, sr: int = SR) -> float:
    """Amplitude of a sinusoid at `freq` (Goertzel over a whole number of periods, Hann-free: exact for an integer
    number of cycles)."""
    n = len(x)
    k = np.arange(n)
    c = np.sum(x.astype(np.float64) * np.cos(2 * np.pi * freq * k / sr))
    s = np.sum(x.astype(np.float64) * np.sin(2 * np.pi * freq * k / sr))
    return float(2.0 * np.hypot(c, s) / n)


def db(x: float) -> float:
    return 20.0 * np.log10(max(abs(x), 1e-30))
