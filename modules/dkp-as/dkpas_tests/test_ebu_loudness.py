# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage F (AT-22, AS4-17, D12): the loudness meter against the minimum-requirements tests of EBU Tech 3341
(cases 1-6, 9-23) and Tech 3342 (cases 1-4), with the documents' tolerances. Signals are synthesised from the
published definitions (dkpas_tests/ebu_signals.py), not taken from the EBU files (see that module). The file-based
meter (dkpas/mastering/loudness.py) and the engine's live meter (fx.loudness) are checked with the same cases."""
import math

import numpy as np
import pytest

from dkpas.mastering.loudness import LoudnessMeter, k_weighting

from . import ebu_signals as E

pytestmark = pytest.mark.skipif(pytest.importorskip("scipy") is None, reason="scipy")


def py_meter(x):
    m = LoudnessMeter(E.SR, x.shape[0])
    m.feed(x)
    return m


def _within(v, want, tol):
    return abs(v - want) <= tol + 1e-9


def check_3341(case, meter_factory):
    """Returns a list of failures (empty = pass) for one Tech 3341 case using a meter with the LoudnessMeter API."""
    x, exp = E.signal_3341(case)
    bad = []
    if case in (10, 13):                                    # file-based: every segment separately
        for i, seg in enumerate(x):
            m = meter_factory(seg)
            r = m.result()
            got = r.max_short_term_lufs if case == 10 else r.max_momentary_lufs
            if not _within(got, exp["maxS" if case == 10 else "maxM"], exp["tol"]):
                bad.append((case, i, got))
        return bad
    m = meter_factory(x)
    r = m.result()
    if "I" in exp and not _within(r.integrated_lufs, exp["I"], exp["tol"]):
        bad.append((case, "I", r.integrated_lufs))
    if "M" in exp:
        mm = m.momentary()
        start = int(round(exp.get("after_s", 0.0) * 100))
        vals = mm[max(0, start - 40 + 1):] if "after_s" in exp else mm
        if len(vals) == 0 or np.max(np.abs(vals - exp["M"])) > exp["tol"] + 1e-9:
            bad.append((case, "M", float(np.min(vals)), float(np.max(vals))))
    if "S" in exp:
        ss = m.short_term()
        start = int(round(exp.get("after_s", 0.0) * 100))
        vals = ss[max(0, start - 300):] if "after_s" in exp else ss
        if len(vals) == 0 or np.max(np.abs(vals - exp["S"])) > exp["tol"] + 1e-9:
            bad.append((case, "S", float(np.min(vals)), float(np.max(vals))))
    for key, win, series in (("maxS_successive", 300, "short_term"), ("maxM_successive", 40, "momentary")):
        if key in exp:
            s = getattr(m, series)()
            ends = (np.arange(len(s)) + win) / 100.0                # window end time of each value (s)
            for (b0, b1), want in zip(exp["bounds"], exp[key]):
                got = float(np.max(s[(ends > b0 + 1e-9) & (ends <= b1 + 1e-9)]))
                if not _within(got, want, exp["tol"]):
                    bad.append((case, key, want, got))
    if "TP" in exp:
        tp = r.true_peak_dbtp
        if not (exp["TP"] - exp["tol_lo"] - 1e-9 <= tp <= exp["TP"] + exp["tol_hi"] + 1e-9):
            bad.append((case, "TP", tp))
    return bad


@pytest.mark.parametrize("case", E.CASES_3341)
def test_tech3341_minimum_requirements_file_meter(case):
    assert check_3341(case, py_meter) == []


@pytest.mark.parametrize("case", E.CASES_3342)
def test_tech3342_loudness_range_file_meter(case):
    x, exp = E.t3342(case)
    lra = py_meter(x).loudness_range()
    assert abs(lra - exp["LRA"]) <= exp["tol"], lra
    x2 = np.concatenate([x, x], axis=1)                     # "unchanged if the signal is repeated"
    assert abs(py_meter(x2).loudness_range() - exp["LRA"]) <= exp["tol"]


def test_k_weighting_reproduces_the_published_48k_coefficients_and_follows_the_rate():
    b1, a1, b2, a2 = k_weighting(48000)
    assert np.allclose(b1, [1.53512485958697, -2.69169618940638, 1.19839281085285], atol=1e-9)
    assert np.allclose(a1[1:], [-1.69065929318241, 0.73248077421585], atol=1e-9)
    assert np.allclose(a2[1:], [-1.99004745483398, 0.99007225036621], atol=1e-9)
    # 1 kHz stereo at -23 dBFS reads -23.0 at 44.1 and 96 kHz too (filters re-designed per rate)
    for sr in (44100, 96000):
        n = sr * 5
        t = np.arange(n) / sr
        x = np.tile(10 ** (-23 / 20) * np.sin(2 * np.pi * 1000 * t), (2, 1))
        m = LoudnessMeter(sr, 2)
        m.feed(x)
        assert abs(m.result().integrated_lufs + 23.0) <= 0.1


def test_streaming_meter_is_chunk_independent_and_bounded():
    x, _ = E.t3341_5()
    whole = py_meter(x).result()
    m = LoudnessMeter(E.SR, 2)
    for i in range(0, x.shape[1], 12345):
        m.feed(x[:, i:i + 12345])
    parts = m.result()
    assert abs(whole.integrated_lufs - parts.integrated_lufs) < 1e-9
    assert abs(whole.true_peak_dbtp - parts.true_peak_dbtp) < 1e-9
    assert abs(whole.loudness_range_lra - parts.loudness_range_lra) < 1e-9
    assert len(m.sub_energies()) == x.shape[1] // 480                     # 8 bytes per 10 ms, not per sample


def test_not_reproducible_cases_are_declared():
    assert E.NOT_REPRODUCIBLE == {"3341": [7, 8], "3342": [5, 6]}


# ---------------- the engine's live meter (fx.loudness), same cases ----------------
class NativeMeter:
    """Feeds the signal through an engine graph input -> fx.loudness in 10 ms blocks and reads the live meter after
    every block (a live meter's display), then a little silence so the true-peak interpolator drains."""

    def __init__(self, x):
        from dkpas.native_bridge import NativeEngine, NativeGraph
        from dkpas.native_params import P
        ch = x.shape[0]
        g = NativeGraph(E.SR, ch)
        g.add_node("in", "input", "", "bus")
        g.node_param("in", P.INPUT_FIRST, 0.0)
        g.node_param("in", P.INPUT_COUNT, 0.0)
        g.add_node("m:loudness", "fx.loudness", "bus", "master")
        g.prepare()
        eng = NativeEngine(E.SR, ch, 480)
        self.M, self.S = [], []
        try:
            eng.open()
            assert eng.set_graph(g) == 0
            n = x.shape[1]
            for i in range(0, n + 4800, 480):
                blk = x[:, i:i + 480] if i < n else np.zeros((ch, 0))
                buf = np.zeros((480, ch), np.float32)
                buf[:blk.shape[1]] = blk.T
                eng._in_buf[:480 * ch] = buf.ravel()
                eng.process_block(480)
                r = eng.loudness("m:loudness")
                if i + 480 <= n:
                    if r["momentary"] is not None:
                        self.M.append(r["momentary"])
                    if r["short_term"] is not None:
                        self.S.append(r["short_term"])
            self.r = eng.loudness("m:loudness")
        finally:
            if not g.transferred:
                g.destroy()
            eng.shutdown()

    def momentary(self):
        return np.array(self.M)

    def short_term(self):
        return np.array(self.S)

    def loudness_range(self):
        return self.r["lra"]

    def result(self):
        class R:
            pass
        out, r = R(), self.r
        out.integrated_lufs = r["integrated"] if r["integrated"] is not None else -math.inf
        out.max_momentary_lufs = r["max_momentary"] if r["max_momentary"] is not None else -math.inf
        out.max_short_term_lufs = r["max_short_term"] if r["max_short_term"] is not None else -math.inf
        out.true_peak_dbtp = r["true_peak_dbtp"] if r["true_peak_dbtp"] is not None else -math.inf
        out.loudness_range_lra = r["lra"]
        return out


def _native_ok():
    from dkpas.native_bridge import is_available
    return is_available()


@pytest.mark.skipif(not _native_ok(), reason="native lib not built")
@pytest.mark.parametrize("case", E.CASES_3341)
def test_tech3341_minimum_requirements_live_engine_meter(case):
    assert check_3341(case, NativeMeter) == []


@pytest.mark.skipif(not _native_ok(), reason="native lib not built")
@pytest.mark.parametrize("case", E.CASES_3342)
def test_tech3342_loudness_range_live_engine_meter(case):
    x, exp = E.t3342(case)
    assert abs(NativeMeter(x).loudness_range() - exp["LRA"]) <= exp["tol"]
