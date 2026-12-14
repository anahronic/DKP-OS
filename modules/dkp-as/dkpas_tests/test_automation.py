# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Automation tests — sample-accurate curves, precedence (AT-20)."""
import numpy as np
import pytest

from dkpas.domain.model import (
    AutomationLane, AutomationPoint, TempoMap, TempoEvent, INTERP_LINEAR, INTERP_STEP,
)
from dkpas.automation import lane_to_samples, resolve_param, render_param_curve

SR = 48000


def _tempo():
    return TempoMap(960, [TempoEvent(0, 120.0)])


class TestCurveEval:
    def test_linear_ramp(self):
        tempo = _tempo()
        # at 120 bpm, tick 960 (1 quarter) = 0.5s = 24000 samples
        lane = AutomationLane(param_id="gain", mode="read", points=[
            AutomationPoint(0, 0.0, INTERP_LINEAR),
            AutomationPoint(960, 1.0, INTERP_LINEAR),
        ])
        resolved = lane_to_samples(lane, tempo, SR)
        assert resolved.samples[0] == 0
        assert resolved.samples[1] == 24000
        assert abs(resolved.value_at(12000) - 0.5) < 1e-6
        assert abs(resolved.value_at(24000) - 1.0) < 1e-6

    def test_step(self):
        tempo = _tempo()
        # tick 480 = 0.25s = 12000 samples
        lane = AutomationLane(param_id="p", mode="read", points=[
            AutomationPoint(0, 0.0, INTERP_STEP),
            AutomationPoint(480, 1.0, INTERP_STEP),
        ])
        resolved = lane_to_samples(lane, tempo, SR)
        assert resolved.value_at(100) == 0.0
        assert resolved.value_at(12000) == 1.0


class TestRenderCurve:
    def test_sample_accurate(self):
        tempo = _tempo()
        lane = AutomationLane(param_id="g", mode="read", points=[
            AutomationPoint(0, 0.0),
            AutomationPoint(960, 1.0),
        ])
        curve = render_param_curve("g", [lane], tempo, SR, 24000, 0.0)
        assert curve[0] == 0.0
        # last sample is just before the end point at sample 24000 (outside array)
        assert abs(curve[-1] - 1.0) < 1e-3
        # midpoint ~ 0.5
        assert abs(curve[12000] - 0.5) < 1e-3

    def test_manual_overridden_by_read(self):
        tempo = _tempo()
        lane = AutomationLane(param_id="g", mode="read", points=[
            AutomationPoint(0, 0.8),
        ])
        v = resolve_param("g", [lane], tempo, SR, 100, manual_value=0.0)
        assert abs(v - 0.8) < 1e-6

    def test_modulator_offset(self):
        tempo = _tempo()
        lane = AutomationLane(param_id="g", mode="read", points=[
            AutomationPoint(0, 0.5),
        ])
        v = resolve_param("g", [lane], tempo, SR, 100, manual_value=0.0, modulators=[0.1])
        assert abs(v - 0.6) < 1e-6
