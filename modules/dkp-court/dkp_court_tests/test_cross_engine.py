# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Cross-engine conformance tests (ТЗ-002 §17): dkp_court.core.xoshiro vs
the ACTUAL dkp-l8-simulation-engine RNG, against golden vectors generated
by running the l8 engine code (benchmarks/xoshiro_golden.json).

When the l8 engine checkout is present locally, the test additionally
compares BOTH implementations live.  No runtime dependency on the engine
is created — the golden vectors travel with this repository.
"""
import json
import os

import pytest

from dkp_court.core.xoshiro import Xoshiro256

GOLDEN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "upstream-benchmarks", "xoshiro_golden.json")  # DKP OS layout
L8_ENGINE = os.environ.get("DKP_L8_ENGINE_PATH", "")
_l8_rng = None
if os.path.isdir(L8_ENGINE):
    import sys
    sys.path.insert(0, L8_ENGINE)
    try:
        from simulation.core.rng import DeterministicRNG as _l8_rng  # type: ignore
    except ImportError:
        _l8_rng = None


@pytest.fixture(scope="module")
def golden():
    with open(GOLDEN, encoding="utf-8") as f:
        return json.load(f)


class TestGoldenConformance:
    def test_golden_file_exists(self, golden):
        assert golden["cases"], "golden vectors missing"

    @pytest.mark.parametrize("case_index", range(7))
    def test_uniform_bit_identical(self, golden, case_index):
        c = golden["cases"][case_index]
        ours = Xoshiro256(c["seed"])
        assert [ours.uniform() for _ in range(8)] == c["uniform_first8"]

    @pytest.mark.parametrize("case_index", range(7))
    def test_randint_bit_identical(self, golden, case_index):
        c = golden["cases"][case_index]
        ours = Xoshiro256(c["seed"])
        assert [ours.randint(0, 99) for _ in range(5)] == \
            c["randint_0_99_first5"]

    def test_fork_streams(self, golden):
        ours = Xoshiro256(42)
        child = ours.fork("zone-a")
        other = Xoshiro256(42).fork("zone-a")
        assert child.uniform() == other.uniform()  # same seed+label
        assert child.uniform() != ours.fork("zone-b").uniform()

    def test_state_snapshot_deterministic(self):
        a = Xoshiro256(7)
        [a.uniform() for _ in range(10)]
        b = Xoshiro256(7)
        [b.uniform() for _ in range(10)]
        assert a.state_snapshot() == b.state_snapshot()


class TestLiveEngineConformance:
    """Runs only when the l8 engine checkout is available (research
    environment); skipped — with an explicit reason — otherwise."""

    @pytest.mark.skipif(_l8_rng is None,
                        reason="PLATFORM: l8 engine checkout not available; golden "
                                "vectors (generated from the real engine) "
                                "already cover conformance")
    def test_live_uniform(self, golden):
        for c in golden["cases"]:
            l8 = _l8_rng(c["seed"])
            ours = Xoshiro256(c["seed"])
            assert [l8.uniform() for _ in range(8)] == \
                [ours.uniform() for _ in range(8)]

    @pytest.mark.skipif(_l8_rng is None,
                        reason="PLATFORM: l8 engine checkout not available")
    def test_live_randint_and_fork(self):
        l8 = _l8_rng(123)
        ours = Xoshiro256(123)
        assert [l8.randint(0, 9) for _ in range(20)] == \
            [ours.randint(0, 9) for _ in range(20)]
        assert l8.fork("x").randint(0, 9) == ours.fork("x").randint(0, 9)
