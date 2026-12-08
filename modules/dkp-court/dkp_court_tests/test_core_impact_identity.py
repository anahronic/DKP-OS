# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Deterministic kernel tests: IMPACT, IDENTITY, detmath."""
import pytest

from dkp_court.core.detmath import D, Interval, exact_div
from dkp_court.core.impact import (ChannelBounds, ImpactError, ImpactSet,
                                   StateReading, measure_channel)
from dkp_court.core.identity import (AttributionBinding, IdentityError,
                                     bind_responsibility, normalise_weights)


class TestDetmath:
    def test_exact_div(self):
        assert exact_div(1, 3) == D("0." + "3" * 50)
        assert exact_div(1, 4) == D("0.25")
        with pytest.raises(ZeroDivisionError):
            exact_div(1, 0)

    def test_interval_ops(self):
        a, b = Interval(D(1), D(2)), Interval(D(3), D(4))
        assert (a + b).hi == D(6)
        assert (a - b).lo == D(-3)
        assert (a * b).hi == D(8)
        c = Interval(D(1), D(2)) / Interval(D(4), D(4))
        assert c.lo == D("0.25")

    def test_interval_div_by_zero_span(self):
        with pytest.raises(ZeroDivisionError):
            Interval(D(-1), D(1)) / Interval(D(-2), D(2))

    def test_interval_invariants(self):
        with pytest.raises(ValueError):
            Interval(D(2), D(1))


class TestImpact:
    def test_measurement_formula(self):
        o = measure_channel(
            channel="c", s0=StateReading("c", 100.0), s1=StateReading("c", 110.0),
            bounds=ChannelBounds("c", 200.0, "test"), dt=1.0,
            reversible=True, reversibility_rule="test-criterion")
        assert abs(o.I - 0.05) < 1e-12
        assert o.R is True and o.X is False
        assert not o.boundary_crossing
        assert o.epistemic.validity.value == "VALID"

    def test_boundary_crossing_flag(self):
        o = measure_channel(
            channel="c", s0=StateReading("c", 0.0), s1=StateReading("c", 250.0),
            bounds=ChannelBounds("c", 200.0, "test"), dt=1.0,
            reversible=False, reversibility_rule="test")
        assert o.boundary_crossing and o.X is True and o.R is False

    def test_no_aggregation_possible(self):
        iset = ImpactSet()
        iset.add(measure_channel(
            "a", StateReading("a", 0), StateReading("a", 10),
            ChannelBounds("a", 100, "t"), 1.0, True, "r"))
        iset.add(measure_channel(
            "b", StateReading("b", 0), StateReading("b", 5),
            ChannelBounds("b", 100, "t"), 1.0, True, "r"))
        with pytest.raises(ImpactError):
            iset.add(measure_channel(
                "a", StateReading("a", 0), StateReading("a", 5),
                ChannelBounds("a", 100, "t"), 1.0, True, "r"))
        assert not hasattr(iset, "aggregate")  # no aggregate API by design

    def test_nonpositive_bounds_rejected(self):
        with pytest.raises(ImpactError):
            ChannelBounds("c", 0, "t")
        with pytest.raises(ImpactError):
            ChannelBounds("c", -5, "t")

    def test_missing_reversibility_rule_incomplete(self):
        o = measure_channel(
            "c", StateReading("c", 0), StateReading("c", 10),
            ChannelBounds("c", 100, "t"), 1.0, None, "")
        assert o.epistemic.confidence.value == "INSUFFICIENT_DATA"

    def test_determinism_same_inputs_same_hash(self):
        def run():
            return measure_channel(
                "c", StateReading("c", 5), StateReading("c", 7),
                ChannelBounds("c", 10, "t"), 2.0, True, "r")
        a, b = run(), run()
        assert a.inputs_hash == b.inputs_hash
        assert a.I == b.I


class TestIdentity:
    def test_normalisation(self):
        assert normalise_weights([1, 3]) == [0.25, 0.75]
        with pytest.raises(IdentityError):
            normalise_weights([0, 0])
        with pytest.raises(IdentityError):
            normalise_weights([-1, 2])

    def test_no_attribution(self):
        out = bind_responsibility("ch", [])
        assert out.state.value == "NO_ATTRIBUTION"
        assert out.epistemic.confidence.value == "INSUFFICIENT_DATA"

    def test_low_confidence_no_attribution(self):
        out = bind_responsibility(
            "ch", [AttributionBinding("ch", "S1", 1.0, "chain")],
            confidence=0.2)
        assert out.state.value == "NO_ATTRIBUTION"
        assert "below minimum" in out.reason

    def test_proportional_distribution(self):
        out = bind_responsibility("ch", [
            AttributionBinding("ch", "S1", 3.0, "c1"),
            AttributionBinding("ch", "S2", 1.0, "c2")])
        w = out.weights()
        assert w["S1"] == 0.75 and w["S2"] == 0.25
        assert abs(sum(w.values()) - 1.0) < 1e-12
