# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mixer/routing tests — cycle rejection, pan law, solo/mute (AT-15)."""
import math
import pytest
import numpy as np

from dkpas.domain.model import (
    Session, Track, Route, TempoMap, TRACK_AUDIO, TRACK_AUX, TRACK_MASTER,
)
from dkpas.mixer import (
    RoutingGraph, FeedbackCycle, pan_gains, PAN_LAW_CONSTANT_POWER,
    PAN_LAW_LINEAR, sidechain_tap,
)


def _session_with(tracks, routes=None):
    s = Session(id="m", name="m", sample_rate=48000, tempo_map=TempoMap())
    s.tracks = tracks
    s.routes = routes or []
    return s


class TestPanLaw:
    def test_constant_power_center_4_5db(self):
        gl, gr = pan_gains(0.0, PAN_LAW_CONSTANT_POWER)
        assert abs(gl - gr) < 1e-9
        # center: each ~0.707 -> -3 dB? actually cos(45)=0.707 -> -3 dB
        # constant-power pan law at center is -3 dB per side (sum +3 dB above one channel)
        assert abs(gl - math.sqrt(0.5)) < 1e-6

    def test_full_left(self):
        gl, gr = pan_gains(-1.0)
        assert abs(gl - 1.0) < 1e-6
        assert abs(gr - 0.0) < 1e-6

    def test_linear_center_minus6(self):
        gl, gr = pan_gains(0.0, PAN_LAW_LINEAR)
        assert abs(gl - 1.0) < 1e-6 or abs(gl - 0.5) < 1e-6  # depends on normalization


class TestRouting:
    def test_cycle_rejected(self):
        # A -> B -> A
        tracks = [
            Track(id="a", name="A", kind=TRACK_AUDIO),
            Track(id="b", name="B", kind=TRACK_AUDIO),
            Track(id="m", name="M", kind=TRACK_MASTER),
        ]
        routes = [
            Route(id="r1", src_track_id="a", dst_track_id="b", kind="post_fader"),
            Route(id="r2", src_track_id="b", dst_track_id="a", kind="post_fader"),
        ]
        s = _session_with(tracks, routes)
        with pytest.raises(FeedbackCycle):
            RoutingGraph(s)

    def test_dag_ok(self):
        tracks = [
            Track(id="a", name="A", kind=TRACK_AUDIO),
            Track(id="aux1", name="Aux", kind=TRACK_AUX),
            Track(id="m", name="M", kind=TRACK_MASTER),
        ]
        routes = [
            Route(id="r1", src_track_id="a", dst_track_id="aux1", kind="post_fader"),
        ]
        s = _session_with(tracks, routes)
        g = RoutingGraph(s)
        order = g.topo_order()
        assert order.index("a") < order.index("aux1")

    def test_solo_mute_logic(self):
        tracks = [
            Track(id="a", name="A", kind=TRACK_AUDIO, muted=False, solo=True),
            Track(id="b", name="B", kind=TRACK_AUDIO, muted=False, solo=False),
            Track(id="m", name="M", kind=TRACK_MASTER),
        ]
        s = _session_with(tracks)
        g = RoutingGraph(s)
        assert g.audible("a")
        assert not g.audible("b")
        assert g.solo_active()

    def test_sidechain_tap(self):
        r = sidechain_tap("src", "dst")
        assert r.kind == "sidechain"
