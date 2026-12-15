# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1-FX (AT-16, D11): every native effect FX-01…FX-11 runs in the native graph and is checked against an
independent expected value: design targets of the filters (gain at the band centre, -3 dB at the corner), the
compressor's static curve, the limiter ceiling (sample peak exactly, true peak by an independent 8x sinc
reconstruction), echo times, reverb decay, saturation transfer and aliasing, modulation, meters."""
import numpy as np
import pytest

from dkpas.native_bridge import is_available
from dkpas.native_params import P

from .r1_util import SR, db, render_graph, sine, tone_amp

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")


def run_fx(fx_type, signal, params=None, frames=None, block=256, ch=2):
    """signal (mono or (ch, n)) -> fx -> master; returns (frames, ch)."""
    sig = np.atleast_2d(np.asarray(signal, np.float32))
    n = frames or sig.shape[1]

    def build(g, assets):
        h = assets.get("sig", sig, SR)
        g.add_node("src", "clips", "", "in")
        g.add_clip("src", h, 0, 0, sig.shape[1])
        g.add_node("fx", fx_type, "in", "master")
        for k, v in (params or {}).items():
            g.node_param("fx", k, v)
    return render_graph(build, n, block=block, ch=ch)


def latency_of(fx_type, params=None):
    from dkpas.native_bridge import NativeGraph
    g = NativeGraph(SR, 2)
    try:
        g.add_node("fx", fx_type, "in", "master")
        g.add_node("s", "send", "", "in")
        for k, v in (params or {}).items():
            g.node_param("fx", k, v)
        g.prepare()
        return g.node_info("fx")["latency"]
    finally:
        g.destroy()


def gain_db_at(fx_type, params, freq, settle=4800, n=48000):
    y = run_fx(fx_type, sine(freq, n + settle, 0.25), params)
    return db(tone_amp(y[settle:settle + n, 0], freq) / 0.25)


# ---------------- FX-01 utility ----------------
def test_fx01_gain_polarity_width_mono():
    x = np.vstack([sine(500, 4800, 0.5), sine(700, 4800, 0.25)])
    y = run_fx("fx.utility", x, {P.GAIN: 0.5, P.POLARITY: 1})
    assert np.max(np.abs(y[:, 0] + 0.5 * x[0])) < 1e-6 and np.max(np.abs(y[:, 1] + 0.5 * x[1])) < 1e-6
    y = run_fx("fx.utility", x, {P.WIDTH: 0.0})                       # width 0 = mono
    assert np.max(np.abs(y[:, 0] - y[:, 1])) < 1e-6
    assert np.max(np.abs(y[:, 0] - 0.5 * (x[0] + x[1]))) < 1e-6


# ---------------- FX-02 parametric EQ ----------------
def test_fx02_bell_and_shelves_hit_their_design_targets():
    bell = {P.EQ_BAND0: 0, P.EQ_BAND0 + 1: 1000, P.EQ_BAND0 + 2: 6.0, P.EQ_BAND0 + 3: 1.0}
    assert abs(gain_db_at("fx.eq", bell, 1000) - 6.0) < 0.1           # AT-16: +-0.5 dB at the band centre
    assert abs(gain_db_at("fx.eq", bell, 100)) < 0.3 and abs(gain_db_at("fx.eq", bell, 10000)) < 0.3
    cut = {P.EQ_BAND0: 0, P.EQ_BAND0 + 1: 2000, P.EQ_BAND0 + 2: -12.0, P.EQ_BAND0 + 3: 2.0}
    assert abs(gain_db_at("fx.eq", cut, 2000) + 12.0) < 0.1
    low = {P.EQ_BAND0: 1, P.EQ_BAND0 + 1: 200, P.EQ_BAND0 + 2: 6.0, P.EQ_BAND0 + 3: 0.7071}
    assert abs(gain_db_at("fx.eq", low, 30) - 6.0) < 0.3 and abs(gain_db_at("fx.eq", low, 5000)) < 0.2
    high = {P.EQ_BAND0 + 4: 2, P.EQ_BAND0 + 5: 5000, P.EQ_BAND0 + 6: -6.0, P.EQ_BAND0 + 7: 0.7071}
    assert abs(gain_db_at("fx.eq", high, 18000) + 6.0) < 0.5 and abs(gain_db_at("fx.eq", high, 300)) < 0.2


def test_fx02_high_and_low_pass_minus_3db_at_the_corner_and_12db_per_octave():
    hp = {P.EQ_HP_ON: 1, P.EQ_HP_FREQ: 400}
    assert abs(gain_db_at("fx.eq", hp, 400) + 3.01) < 0.1
    assert gain_db_at("fx.eq", hp, 100) < -23.0                       # 2 octaves below: ~-24 dB
    lp = {P.EQ_LP_ON: 1, P.EQ_LP_FREQ: 2000}
    assert abs(gain_db_at("fx.eq", lp, 2000) + 3.01) < 0.1
    assert gain_db_at("fx.eq", lp, 8000) < -23.0


# ---------------- FX-03 compressor ----------------
def test_fx03_static_curve_and_attack():
    prm = {P.DYN_THRESHOLD: -20.0, P.DYN_RATIO: 4.0, P.DYN_ATTACK: 1.0, P.DYN_RELEASE: 50.0, P.DYN_KNEE: 0.0}
    for in_db in (-30.0, -12.0, -4.0):
        amp = 10 ** (in_db / 20)
        y = run_fx("fx.comp", sine(1000, SR, amp), prm)
        out = tone_amp(y[SR // 2:, 0], 1000)
        expect = in_db if in_db < -20 else -20 + (in_db + 20) / 4.0   # peak detector: level = sine peak
        assert abs(db(out) - expect) < 0.5, (in_db, db(out), expect)
    # makeup and parallel mix are linear on top
    y = run_fx("fx.comp", sine(1000, SR, 10 ** (-4 / 20)), {**prm, P.DYN_MAKEUP: 6.0})
    assert abs(db(tone_amp(y[SR // 2:, 0], 1000)) - (-16 + 6)) < 0.5


def test_fx03_sidechain_ducks_on_the_key_signal_only():
    music = sine(220, SR, 0.25)
    key = np.zeros(SR, np.float32)
    key[SR // 2:] = 0.9                                               # key signal from 0.5 s

    def build(g, assets):
        g.add_node("m", "clips", "", "in"); g.add_clip("m", assets.get("m", music, SR), 0, 0, SR)
        g.add_node("k", "clips", "", "key"); g.add_clip("k", assets.get("k", key, SR), 0, 0, SR)
        g.add_node("c", "fx.comp", "in", "master")
        g.set_sidechain("c", "key")
        for k, v in {P.DYN_THRESHOLD: -30.0, P.DYN_RATIO: 10.0, P.DYN_ATTACK: 1.0, P.DYN_RELEASE: 20.0,
                     P.DYN_SIDECHAIN: 1.0}.items():
            g.node_param("c", k, v)
    y = render_graph(build, SR)
    before = tone_amp(y[SR // 4:SR // 2, 0], 220)
    after = tone_amp(y[3 * SR // 4:, 0], 220)
    assert abs(before - 0.25) < 0.005                                 # no key: untouched
    assert db(after / before) < -20.0                                 # key present: ducked


# ---------------- FX-04 limiter ----------------
def _true_peak(x):
    """Independent reconstruction: 8x band-limited (windowed sinc, 128 taps per side) — not the engine's filter."""
    up = 8
    n = len(x)
    t = np.arange(-128 * up, 128 * up + 1) / up
    h = np.sinc(t) * np.kaiser(len(t), 10.0)
    z = np.zeros(n * up)
    z[::up] = x
    return float(np.max(np.abs(np.convolve(z, h, mode="same"))))


def test_fx04_sample_peak_ceiling_is_exact_and_latency_is_reported():
    rng = np.random.default_rng(7)
    x = (rng.standard_normal(SR) * 0.6).astype(np.float32)            # peaks far above the ceiling
    prm = {P.LIM_CEILING: -1.0, P.LIM_TRUE_PEAK: 0, P.LIM_LOOKAHEAD: 5.0}
    y = run_fx("fx.limiter", x, prm)
    assert np.max(np.abs(y)) <= 10 ** (-1 / 20) + 1e-6
    lat = latency_of("fx.limiter", prm)
    assert lat == 240                                                 # 5 ms at 48 kHz
    quiet = run_fx("fx.limiter", sine(1000, SR, 0.1), prm)            # below the ceiling: delayed, unchanged
    assert np.max(np.abs(quiet[lat + 100:, 0] - sine(1000, SR, 0.1)[100:SR - lat])) < 1e-6


def test_fx04_true_peak_mode_bounds_intersample_peaks():
    # fs/4 sine at 45 degrees: sample peaks 0.707 of the true peak (worst case for sample-peak limiting)
    n = SR
    x = (0.99 * np.sin(2 * np.pi * (SR / 4) * np.arange(n) / SR + np.pi / 4)).astype(np.float32)
    sp = run_fx("fx.limiter", x * 1.3, {P.LIM_CEILING: -1.0, P.LIM_TRUE_PEAK: 0})
    tp = run_fx("fx.limiter", x * 1.3, {P.LIM_CEILING: -1.0, P.LIM_TRUE_PEAK: 1})
    ceiling = 10 ** (-1 / 20)
    assert _true_peak(sp[2000:, 0]) > ceiling * 1.2                   # sample peak only: overs remain
    assert _true_peak(tp[2000:, 0]) <= ceiling * 10 ** (0.3 / 20)     # true peak: within 0.3 dB
    assert latency_of("fx.limiter", {P.LIM_TRUE_PEAK: 1, P.LIM_LOOKAHEAD: 5.0}) == 240 + 8


# ---------------- FX-05 gate / expander ----------------
def test_fx05_gate_closes_below_threshold_and_opens_above():
    x = np.concatenate([sine(300, SR // 2, 0.002), sine(300, SR // 2, 0.5)])
    y = run_fx("fx.gate", x, {P.DYN_THRESHOLD: -40.0, P.DYN_RANGE: -80.0, P.DYN_ATTACK: 0.5, P.DYN_RELEASE: 20.0})
    assert db(tone_amp(y[SR // 4:SR // 2, 0], 300) / 0.002) < -60       # closed: range applied
    assert abs(db(tone_amp(y[3 * SR // 4:, 0], 300) / 0.5)) < 0.1       # open: unity
    silent = run_fx("fx.gate", np.zeros(SR, np.float32), {})
    assert np.max(np.abs(silent)) == 0.0


# ---------------- FX-06 delay ----------------
def test_fx06_echo_time_feedback_and_tempo_sync():
    imp = np.zeros(SR, np.float32)
    imp[100] = 1.0
    y = run_fx("fx.delay", imp, {P.DLY_TIME_MS: 100.0, P.DLY_FEEDBACK: 0.5, P.DLY_MIX: 1.0, P.DLY_DAMP_HZ: 24000})
    peaks = np.flatnonzero(np.abs(y[:, 0]) > 0.2)
    assert list(peaks[:2]) == [100 + 4800, 100 + 9600]
    assert abs(y[100 + 9600, 0] - 0.5) < 0.01                          # second echo = feedback
    # synced: 1 beat at the graph tempo (default 120 BPM) = 0.5 s
    ys = run_fx("fx.delay", imp, {P.DLY_SYNC: 1, P.DLY_BEATS: 1.0, P.DLY_MIX: 1.0, P.DLY_FEEDBACK: 0.0})
    assert int(np.argmax(np.abs(ys[:, 0]))) == 100 + SR // 2


# ---------------- FX-07 reverb ----------------
def test_fx07_reverb_tail_is_finite_and_decays_with_rt60():
    imp = np.zeros(4 * SR, np.float32)
    imp[0] = 1.0
    y = run_fx("fx.reverb", imp, {P.REV_DECAY: 1.0, P.REV_MIX: 1.0, P.REV_PREDELAY: 0.0}, frames=4 * SR)
    assert np.all(np.isfinite(y))
    e = y[:, 0].astype(np.float64) ** 2
    edc = np.cumsum(e[::-1])[::-1]                                    # Schroeder integration
    edc_db = 10 * np.log10(edc / edc[0] + 1e-30)
    t5, t35 = np.argmax(edc_db < -5), np.argmax(edc_db < -35)
    rt60 = (t35 - t5) / SR * 2.0                                      # T30 extrapolated
    assert 0.7 < rt60 < 1.4, rt60
    assert np.max(np.abs(y[3 * SR:, 0])) < 1e-3                       # long after 3 x RT60: gone


# ---------------- FX-08 saturator ----------------
def test_fx08_transfer_curve_and_oversampling_reduces_aliasing():
    x = np.full(4800, 0.5, np.float32)
    y = run_fx("fx.saturator", x, {P.SAT_DRIVE: 0.0, P.SAT_OUT: 0.0, P.SAT_MODE: 0})
    assert abs(y[1000, 0] - np.tanh(0.5)) < 1e-6
    y = run_fx("fx.saturator", x, {P.SAT_DRIVE: 0.0, P.SAT_MODE: 1})
    assert abs(y[1000, 0] - 0.5) < 1e-6                               # hard clip below 1: linear
    # 7 kHz at high drive: harmonics above Nyquist fold back; measure energy at a folded harmonic (5*7k=35k ->13k)
    f = 7000.0
    plain = run_fx("fx.saturator", sine(f, SR, 0.8), {P.SAT_DRIVE: 24.0, P.SAT_MODE: 1, P.SAT_OVERSAMPLE: 1})
    over = run_fx("fx.saturator", sine(f, SR, 0.8), {P.SAT_DRIVE: 24.0, P.SAT_MODE: 1, P.SAT_OVERSAMPLE: 4})
    alias = 48000 - 5 * f                                             # 13 kHz
    assert db(tone_amp(over[4800:, 0], alias)) < db(tone_amp(plain[4800:, 0], alias)) - 10
    assert latency_of("fx.saturator", {P.SAT_OVERSAMPLE: 4}) == 16


# ---------------- FX-09 chorus / flanger ----------------
def test_fx09_modulated_delay_creates_sidebands_and_static_delay_is_exact():
    y = run_fx("fx.chorus", sine(1000, SR, 0.5), {P.CHO_RATE: 5.0, P.CHO_DEPTH: 5.0, P.CHO_DELAY: 10.0,
                                                  P.CHO_MIX: 1.0, P.CHO_FEEDBACK: 0.0})
    spec = np.abs(np.fft.rfft(y[4800:4800 + 38400, 0] * np.hanning(38400)))
    main = spec[int(1000 / SR * 38400)]
    side = max(spec[int((1000 + 5) / SR * 38400)], spec[int((1000 - 5) / SR * 38400)])
    assert side > main * 0.05                                         # frequency modulation present
    imp = np.zeros(4800, np.float32)
    imp[10] = 1.0
    z = run_fx("fx.chorus", imp, {P.CHO_DEPTH: 0.0, P.CHO_DELAY: 10.0, P.CHO_MIX: 1.0})
    assert int(np.argmax(np.abs(z[:, 0]))) == 10 + 480                 # depth 0: a plain 10 ms delay


# ---------------- FX-10 filter ----------------
def test_fx10_svf_corner_slope_and_modes():
    lp = {P.FLT_MODE: 0, P.FLT_CUTOFF: 1000.0, P.FLT_RES: 0.7071}
    assert abs(gain_db_at("fx.filter", lp, 1000) + 3.01) < 0.15
    assert gain_db_at("fx.filter", lp, 4000) < -23
    hp = {P.FLT_MODE: 1, P.FLT_CUTOFF: 1000.0, P.FLT_RES: 0.7071}
    assert abs(gain_db_at("fx.filter", hp, 1000) + 3.01) < 0.15 and gain_db_at("fx.filter", hp, 250) < -23
    notch = {P.FLT_MODE: 3, P.FLT_CUTOFF: 1000.0, P.FLT_RES: 2.0}
    assert gain_db_at("fx.filter", notch, 1000) < -40


# ---------------- FX-11 meter / analyzer ----------------
def test_fx11_meter_reports_peak_rms_and_spectrum_data():
    from dkpas.native_bridge import NativeEngine
    seen = {}

    def hook(eng: NativeEngine):
        seen["eng"] = eng
    sig = sine(1000, SR, 0.5)

    def build(g, assets):
        g.add_node("src", "clips", "", "in"); g.add_clip("src", assets.get("s", sig, SR), 0, 0, SR)
        g.add_node("fx", "fx.meter", "in", "master")
    from dkpas.native_bridge import AssetCache, NativeGraph
    assets = AssetCache()
    g = NativeGraph(SR, 2)
    build(g, assets)
    g.prepare()
    eng = NativeEngine(SR, 2, 1024)
    try:
        eng.open(); eng.set_graph(g)
        for _ in range(20):
            out = eng.process_block(1024)
        pk_l, pk_r, rms_l, rms_r = eng.node_meter("fx")
        assert abs(pk_l - 0.5) < 1e-3 and abs(rms_l - 0.5 / np.sqrt(2)) < 2e-3
        scope = eng.read_scope("fx", 4096)
        assert len(scope) == 4096
        spec = np.abs(np.fft.rfft(scope * np.hanning(4096)))
        assert abs(np.argmax(spec) * SR / 4096 - 1000) < SR / 4096 + 1
        assert np.max(np.abs(out.reshape(-1, 2)[:, 0])) <= 0.5 + 1e-6  # pass-through
    finally:
        eng.shutdown()
        assets.clear()


def test_all_effects_are_finite_and_block_size_independent():
    rng = np.random.default_rng(3)
    x = (rng.standard_normal(SR // 2) * 0.3).astype(np.float32)
    for fx in ("fx.utility", "fx.eq", "fx.comp", "fx.limiter", "fx.gate", "fx.delay", "fx.reverb", "fx.saturator",
               "fx.chorus", "fx.filter", "fx.meter"):
        a = run_fx(fx, x, block=256)
        b = run_fx(fx, x, block=1000)                                 # a non-multiple block size
        assert np.all(np.isfinite(a)), fx
        assert np.max(np.abs(a - b)) <= 1e-6, (fx, float(np.max(np.abs(a - b))))
