# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1-INST (AT-13, AT-14, AS3-05, D11): native synth, sampler and drum rack under scheduled MIDI — pitch, polyphony,
voice limit, envelope, sustain pedal, glide, sample-accurate note start, sampler transposition/loop/reverse/zones,
drum pads, choke groups, pad outputs; non-silent and deterministic."""
import numpy as np
import pytest

from dkpas.native_bridge import MIDI_CC, MIDI_NOTE_OFF, MIDI_NOTE_ON, is_available
from dkpas.native_params import P

from .r1_util import SR, render_graph, sine, tone_amp

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")


def run_inst(kind, events, frames, params=None, samples=(), block=256):
    """events: [(sample, kind, channel, d1, d2)]"""
    def build(g, assets):
        g.add_node("i", kind, "", "master")
        for k, v in (params or {}).items():
            g.node_param("i", k, v)
        for slot, sig, root, lo, hi in samples:
            g.set_sample("i", slot, assets.get(f"s{slot}", sig, SR), root, lo, hi)
        if events:
            ev = list(zip(*events))
            g.add_midi64("i", *ev)
    return render_graph(build, frames, block=block)[:, 0]


def peak_freq(x, sr=SR):
    n = len(x)
    spec = np.abs(np.fft.rfft(x * np.hanning(n), 8 * n))
    k = int(np.argmax(spec))
    return k * sr / (8 * n)


PURE = {P.SYN_OSC1_WAVE: 0, P.SYN_OSC1_MIX: 1.0, P.SYN_OSC2_MIX: 0.0, P.SYN_CUTOFF: 20000, P.SYN_FENV: 0,
        P.SYN_A: 0.0, P.SYN_D: 0.0, P.SYN_S: 1.0, P.SYN_R: 0.05, P.SYN_LEVEL_DB: 0.0, P.SYN_VEL: 0.0}


def test_synth_a4_is_440_hz_and_tuning_follows():
    x = run_inst("synth", [(0, MIDI_NOTE_ON, 0, 69, 100)], SR, PURE)
    assert abs(peak_freq(x[4800:]) - 440.0) < 0.5
    assert abs(np.max(np.abs(x[4800:])) - 1.0) < 0.02                 # sine, level 0 dB, velocity off
    y = run_inst("synth", [(0, MIDI_NOTE_ON, 0, 69, 100)], SR, {**PURE, P.SYN_TUNE: 442.0})
    assert abs(peak_freq(y[4800:]) - 442.0) < 0.5


def test_synth_polyphony_voice_limit_and_sample_accurate_start():
    notes = [(1000, MIDI_NOTE_ON, 0, 60, 100), (1000, MIDI_NOTE_ON, 0, 64, 100), (1000, MIDI_NOTE_ON, 0, 67, 100)]
    x = run_inst("synth", notes, SR, PURE)
    for note in (60, 64, 67):
        f = 440.0 * 2 ** ((note - 69) / 12)
        assert tone_amp(x[4800:4800 + 38400], f) > 0.5, note
    assert np.max(np.abs(x[:1000])) == 0.0 and abs(x[1001]) > 0.0       # starts exactly at sample 1000
    mono = run_inst("synth", notes, SR, {**PURE, P.SYN_POLY: 1})        # one voice: only the last note sounds
    assert tone_amp(mono[4800:43200], 440.0 * 2 ** ((67 - 69) / 12)) > 0.5
    assert tone_amp(mono[4800:43200], 440.0 * 2 ** ((60 - 69) / 12)) < 0.01


def test_synth_envelope_release_and_sustain_pedal():
    env = {**PURE, P.SYN_A: 0.1, P.SYN_D: 0.0, P.SYN_S: 1.0, P.SYN_R: 0.2}
    x = run_inst("synth", [(0, MIDI_NOTE_ON, 0, 69, 100), (SR // 2, MIDI_NOTE_OFF, 0, 69, 0)], SR, env)
    a = np.abs(x)
    assert a[: int(0.05 * SR)].max() < 0.55                             # half way through a 100 ms attack
    assert a[int(0.2 * SR):int(0.45 * SR)].max() > 0.98                 # sustain
    assert a[int(0.75 * SR):].max() == 0.0                              # released within 200 ms
    held = run_inst("synth", [(0, MIDI_CC, 0, 64, 127), (0, MIDI_NOTE_ON, 0, 69, 100),
                              (SR // 4, MIDI_NOTE_OFF, 0, 69, 0), (int(0.75 * SR), MIDI_CC, 0, 64, 0)], SR, env)
    h = np.abs(held)
    assert h[int(0.5 * SR):int(0.7 * SR)].max() > 0.98                  # pedal holds past note-off
    assert h[int(0.98 * SR):].max() == 0.0                              # pedal up: released


def test_synth_glide_and_velocity():
    gl = {**PURE, P.SYN_GLIDE: 0.2}
    x = run_inst("synth", [(0, MIDI_NOTE_ON, 0, 57, 100), (SR // 2, MIDI_NOTE_OFF, 0, 57, 0),
                           (SR // 2, MIDI_NOTE_ON, 0, 69, 100)], SR, gl)
    early = peak_freq(x[SR // 2:SR // 2 + 2400])                        # first 50 ms of the second note
    late = peak_freq(x[SR - 9600:])
    assert early < 400 and abs(late - 440) < 2
    v = run_inst("synth", [(0, MIDI_NOTE_ON, 0, 69, 32)], SR // 4, {**PURE, P.SYN_VEL: 1.0})
    assert abs(np.max(np.abs(v[2400:])) - 32 / 127) < 0.02


def test_synth_subtractive_filter_and_noise_are_audible_and_deterministic():
    full = {P.SYN_OSC1_WAVE: 2, P.SYN_OSC2_WAVE: 3, P.SYN_OSC2_MIX: 0.5, P.SYN_NOISE: 0.1, P.SYN_CUTOFF: 800,
            P.SYN_RES: 4.0, P.SYN_LFO_PITCH: 0.2, P.SYN_LFO_CUTOFF: 1.0}
    ev = [(0, MIDI_NOTE_ON, 0, 48, 110), (SR // 2, MIDI_NOTE_OFF, 0, 48, 0)]
    a = run_inst("synth", ev, SR, full)
    b = run_inst("synth", ev, SR, full, block=777)
    assert np.sqrt(np.mean(a[:SR // 2] ** 2)) > 0.02
    assert np.max(np.abs(a - b)) < 1e-6                                  # deterministic, block-size independent
    spec = np.abs(np.fft.rfft(a[4800:28800]))
    lo = spec[: int(1000 / SR * 24000)].sum()
    hi = spec[int(4000 / SR * 24000):].sum()
    assert hi < lo * 0.2                                                 # low-pass audible on a saw


def test_sampler_root_transpose_reverse_loop_and_zones():
    tone = sine(1000, SR // 2, 0.8)                                      # 0.5 s sample, root 60
    base = {P.SMP_A: 0.0, P.SMP_R: 0.01, P.SMP_LEVEL_DB: 0.0, P.SMP_VEL: 0.0}
    x = run_inst("sampler", [(0, MIDI_NOTE_ON, 0, 72, 100)], SR // 4, base, [(0, tone, 60, 0, 127)])
    assert abs(peak_freq(x[480:]) - 2000) < 3                           # +12 semitones
    loop = run_inst("sampler", [(0, MIDI_NOTE_ON, 0, 60, 100)], SR, {**base, P.SMP_LOOP: 1}, [(0, tone, 60, 0, 127)])
    assert np.max(np.abs(loop[int(0.7 * SR):])) > 0.7                   # sounds beyond the 0.5 s sample
    once = run_inst("sampler", [(0, MIDI_NOTE_ON, 0, 60, 100)], SR, base, [(0, tone, 60, 0, 127)])
    assert np.max(np.abs(once[int(0.6 * SR):])) == 0.0
    ramp = np.linspace(0, 1, 4800).astype(np.float32)
    rev = run_inst("sampler", [(0, MIDI_NOTE_ON, 0, 60, 100)], 4800, {**base, P.SMP_REVERSE: 1, P.SMP_INTERP: 1},
                   [(0, ramp, 60, 0, 127)])
    assert rev[10] > 0.9 and rev[4700] < 0.1                             # played backwards
    low, high = sine(500, 4800, 0.5), sine(3000, 4800, 0.5)
    z = run_inst("sampler", [(0, MIDI_NOTE_ON, 0, 40, 100)], 4800, base,
                 [(0, low, 40, 0, 59), (1, high, 80, 60, 127)])
    assert abs(peak_freq(z[200:]) - 500) < 5                             # key range selects the zone


def test_drum_rack_pads_choke_level_pan_and_outputs():
    kick, snare = sine(60, SR // 2, 0.9), sine(400, SR // 2, 0.9)
    prm = {P.DRUM_LEVEL_DB: 0.0}
    x = run_inst("drumrack", [(0, MIDI_NOTE_ON, 9, 36, 127), (SR // 2, MIDI_NOTE_ON, 9, 37, 127)], SR, prm,
                 [(0, kick, 60, 0, 127), (1, snare, 60, 0, 127)])
    assert abs(peak_freq(x[1000:SR // 2 - 1000]) - 60) < 2 and abs(peak_freq(x[SR // 2 + 1000:]) - 400) < 3
    choke = {**prm, 0 * 4 + P.PAD_CHOKE: 1, 1 * 4 + P.PAD_CHOKE: 1}
    c = run_inst("drumrack", [(0, MIDI_NOTE_ON, 9, 36, 127), (SR // 4, MIDI_NOTE_ON, 9, 37, 127)], SR // 2, choke,
                 [(0, kick, 60, 0, 127), (1, snare, 60, 0, 127)])
    assert tone_amp(c[SR // 4 + 960:SR // 2], 60) < 0.01                 # kick choked by the snare
    quiet = run_inst("drumrack", [(0, MIDI_NOTE_ON, 9, 36, 127)], SR // 4, {**prm, 0 * 4 + P.PAD_LEVEL: 0.25},
                     [(0, kick, 60, 0, 127)])
    assert abs(np.max(np.abs(quiet)) - 0.9 * 0.25) < 0.01

    def build(g, assets):                                                # pad 1 to its own output bus
        g.add_node("d", "drumrack", "", "master")
        g.add_aux_out("d", "padbus")
        g.node_param("d", P.DRUM_LEVEL_DB, 0.0)
        g.node_param("d", P.PAD_OUT0 + 1, 1)
        g.set_sample("d", 0, assets.get("k", kick, SR), 60, 0, 127)
        g.set_sample("d", 1, assets.get("s", snare, SR), 60, 0, 127)
        g.add_midi64("d", [0, 0], [MIDI_NOTE_ON] * 2, [9, 9], [36, 37], [127, 127])
        g.add_node("mute_pad", "gain", "padbus", "master")
        g.node_param("mute_pad", P.MUTE, 1)
    y = render_graph(build, SR // 4)[:, 0]
    assert tone_amp(y[2000:], 60) > 0.5 and tone_amp(y[2000:], 400) < 0.01   # the routed pad is muted separately
