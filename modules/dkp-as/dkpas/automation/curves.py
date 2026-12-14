# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Automation — sample-accurate curve evaluation and precedence resolution.

Automation lanes live on the domain Track (``Track.automation``). This
module resolves, for any parameter at any sample, the final value given:

  manual value (track strip)  -- base
  clip-relative modulation    -- P1 (future)
  track automation lane       -- overrides manual in write modes
  LFO / envelope modulators   -- P1, multiply/offset (documented precedence)

For native gain/pan/mute/send/FX parameters the resolution is sample-
accurate (AT-20). For plugin parameters that only support block accuracy,
the limitation is disclosed by the device's ``latency_samples``/tail and a
per-device ``block_accuracy_params`` set (P1).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

from ..domain.model import AutomationLane, AutomationPoint, INTERP_LINEAR, INTERP_STEP, TempoMap


@dataclass
class ResolvedAutomation:
    param_id: str
    # sample positions and values, sorted
    samples: np.ndarray
    values: np.ndarray
    interp: str   # linear | step

    def value_at(self, sample: int, default: float = 0.0) -> float:
        if self.samples.shape[0] == 0:
            return default
        if sample <= int(self.samples[0]):
            return float(self.values[0])
        if sample >= int(self.samples[-1]):
            return float(self.values[-1])
        idx = int(np.searchsorted(self.samples, sample))
        s0, s1 = float(self.samples[idx - 1]), float(self.samples[idx])
        v0, v1 = float(self.values[idx - 1]), float(self.values[idx])
        if self.interp == INTERP_STEP or s1 == s0:
            return v0
        t = (sample - s0) / (s1 - s0)
        return v0 + (v1 - v0) * t


def lane_to_samples(lane: AutomationLane, tempo: TempoMap, sr: float) -> ResolvedAutomation:
    """Convert tick-based automation points to sample positions."""
    if not lane.points:
        return ResolvedAutomation(lane.param_id,
                                  np.zeros(0, dtype=np.int64),
                                  np.zeros(0, dtype=np.float64),
                                  INTERP_LINEAR)
    pts = sorted(lane.points, key=lambda p: p.tick)
    samples = np.array([int(round(tempo.tick_to_seconds(p.tick) * sr)) for p in pts],
                       dtype=np.int64)
    values = np.array([p.value for p in pts], dtype=np.float64)
    interps = [p.interp for p in pts]
    # use the first non-step interp; step takes precedence if any point is step
    interp = INTERP_STEP if any(i == INTERP_STEP for i in interps) else INTERP_LINEAR
    return ResolvedAutomation(lane.param_id, samples, values, interp)


def resolve_param(param_id: str, lanes: List[AutomationLane], tempo: TempoMap,
                  sr: float, sample: int, manual_value: float,
                  modulators: Optional[List[float]] = None) -> float:
    """Resolve the final value of a parameter at ``sample``.

    Precedence (documented): manual is the base; an automation lane in read
    mode overrides the manual value within its time range; modulators
    (LFO/env-follower, P1) are summed as an offset and then clipped to the
    parameter range by the caller.
    """
    value = manual_value
    for lane in lanes:
        if lane.param_id != param_id:
            continue
        if lane.mode == "read":
            resolved = lane_to_samples(lane, tempo, sr)
            v = resolved.value_at(sample, default=manual_value)
            value = v
            break
    if modulators:
        value = value + sum(modulators)
    return value


def render_param_curve(param_id: str, lanes: List[AutomationLane], tempo: TempoMap,
                       sr: float, n_samples: int, manual_value: float,
                       modulator_curve: Optional[np.ndarray] = None) -> np.ndarray:
    """Render a full-block parameter curve (sample-accurate)."""
    out = np.full(n_samples, float(manual_value), dtype=np.float32)
    for lane in lanes:
        if lane.param_id != param_id or lane.mode != "read":
            continue
        resolved = lane_to_samples(lane, tempo, sr)
        if resolved.samples.shape[0] == 0:
            continue
        # vectorized piecewise interpolation
        s = np.arange(n_samples, dtype=np.float64)
        xs = resolved.samples
        ys = resolved.values
        if resolved.interp == INTERP_STEP:
            idx = np.searchsorted(xs, s, side="right") - 1
            idx = np.clip(idx, 0, len(ys) - 1)
            out[:] = ys[idx].astype(np.float32)
        else:
            idx = np.clip(np.searchsorted(xs, s, side="right") - 1, 0, len(ys) - 2)
            s0 = xs[idx]; s1 = xs[idx + 1]
            v0 = ys[idx]; v1 = ys[idx + 1]
            t = np.where(s1 > s0, (s - s0) / np.maximum(1, (s1 - s0)), 0.0)
            out[:] = (v0 + (v1 - v0) * t).astype(np.float32)
        break
    if modulator_curve is not None and modulator_curve.shape[0] == n_samples:
        out = out + modulator_curve.astype(np.float32)
    return out


__all__ = [
    "ResolvedAutomation", "lane_to_samples", "resolve_param", "render_param_curve",
]
