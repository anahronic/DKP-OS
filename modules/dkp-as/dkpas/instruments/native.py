# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Native instruments (AS-INST): subtractive synth, sampler, drum rack.

Each instrument implements the ``Instrument`` interface:
  - ``note_on(midi, vel, channel, sample)``
  - ``note_off(midi, channel, sample)``
  - ``all_sound_off(sample)``
  - ``process_block(n) -> (channels, n) float32``
  - ``set_param(id, value)``, ``state_dict()``, ``load_state()``
  - ``latency_samples()``, ``active_voices()``

Voices are allocated and stolen (oldest-first). Presets are JSON dicts.
Determinism: when ``seed`` is fixed and randomness is disabled, rendering
the same MIDI yields byte-identical audio (AT-14, AT-10).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from ..dsp.primitives import (
    ADSR, FILTER_LP, StateVariableFilter, lfo_render, midi_to_freq,
    osc_bl_saw, osc_bl_square, osc_bl_triangle, osc_pulse, osc_sine, osc_noise,
)
from ..util import SeededRNG, db_to_gain, denormal_suppress


# --------------------------------------------------------------------------
# Base
# --------------------------------------------------------------------------

class Instrument:
    INST_ID: str = ""
    INST_NAME: str = ""
    MAX_VOICES: int = 64

    def __init__(self, sr: float, channels: int = 2) -> None:
        self.sr = float(sr)
        self.channels = int(channels)
        self._params: Dict[str, float] = {}
        self._seed = 0
        self._rng = SeededRNG(0)

    # ---- param API ------------------------------------------------------
    def set_param(self, param_id: str, value: float) -> None:
        self._params[param_id] = float(value)

    def set_params(self, d: Dict[str, float]) -> None:
        for k, v in d.items():
            self.set_param(k, v)

    def get_param(self, param_id: str, default: float = 0.0) -> float:
        return self._params.get(param_id, default)

    def state_dict(self) -> Dict[str, float]:
        return {"_seed": float(self._seed), **dict(self._params)}

    def load_state(self, d: Dict[str, float]) -> None:
        self._seed = int(d.get("_seed", 0))
        self._rng = SeededRNG(self._seed)
        for k, v in d.items():
            if k == "_seed":
                continue
            self._params[k] = float(v)

    def param_schema(self) -> List[Dict[str, object]]:
        return []

    # ---- MIDI / DSP contract --------------------------------------------
    def note_on(self, midi: int, velocity: int, channel: int, sample: int) -> None:
        raise NotImplementedError

    def note_off(self, midi: int, channel: int, sample: int) -> None:
        raise NotImplementedError

    def control(self, cc: int, value: int, channel: int, sample: int) -> None:
        pass

    def pitch_bend(self, value: int, channel: int, sample: int) -> None:
        pass

    def all_sound_off(self, sample: int) -> None:
        raise NotImplementedError

    def process_block(self, n: int) -> np.ndarray:
        raise NotImplementedError

    def latency_samples(self) -> int:
        return 0

    def active_voices(self) -> int:
        return 0

    def reset(self) -> None:
        raise NotImplementedError

    def render_seconds(self, seconds: float) -> np.ndarray:
        n = int(seconds * self.sr)
        return self.process_block(n)


# --------------------------------------------------------------------------
# Subtractive synth
# --------------------------------------------------------------------------

OSC_SINE = "sine"
OSC_TRIANGLE = "triangle"
OSC_SAW = "saw"
OSC_PULSE = "pulse"
OSC_NOISE = "noise"


@dataclass
class SynthVoice:
    midi: int
    velocity: float           # 0..1
    channel: int
    start_sample: int
    osc_phase: float = 0.0
    env: ADSR = field(default_factory=ADSR)
    env_pos: int = 0
    gate_samples: int = 0
    released: bool = False
    release_at: int = -1
    filter: Optional[StateVariableFilter] = None
    alive: bool = True
    glide_from_hz: float = 0.0
    glide_to_hz: float = 0.0
    glide_samples: int = 0
    glide_pos: int = 0


class SubtractiveSynth(Instrument):
    INST_ID = "INST-SUB"
    INST_NAME = "Subtractive Synth"
    MAX_VOICES = 32

    PARAMS_SCHEMA = [
        {"param_id": "osc1_type", "name": "Osc 1 Wave", "min": 0, "max": 4, "default": 2, "unit": ""},
        {"param_id": "osc1_octave", "name": "Osc 1 Octave", "min": -3, "max": 3, "default": 0, "unit": ""},
        {"param_id": "osc1_detune", "name": "Osc 1 Detune", "min": -50, "max": 50, "default": 0, "unit": "cents"},
        {"param_id": "osc1_mix", "name": "Osc 1 Mix", "min": 0, "max": 1, "default": 0.7, "unit": ""},
        {"param_id": "osc2_type", "name": "Osc 2 Wave", "min": 0, "max": 4, "default": 0, "unit": ""},
        {"param_id": "osc2_octave", "name": "Osc 2 Octave", "min": -3, "max": 3, "default": 0, "unit": ""},
        {"param_id": "osc2_detune", "name": "Osc 2 Detune", "min": -50, "max": 50, "default": 7, "unit": "cents"},
        {"param_id": "osc2_mix", "name": "Osc 2 Mix", "min": 0, "max": 1, "default": 0.3, "unit": ""},
        {"param_id": "noise_mix", "name": "Noise Mix", "min": 0, "max": 1, "default": 0.0, "unit": ""},
        {"param_id": "filter_cutoff", "name": "Filter Cutoff", "min": 20, "max": 20000, "default": 4000, "unit": "Hz"},
        {"param_id": "filter_reso", "name": "Filter Reso", "min": 0.1, "max": 20, "default": 1.0, "unit": ""},
        {"param_id": "filter_env_amt", "name": "Env->Cutoff", "min": -2, "max": 2, "default": 0.3, "unit": ""},
        {"param_id": "attack", "name": "Attack", "min": 0, "max": 5, "default": 0.01, "unit": "s"},
        {"param_id": "decay", "name": "Decay", "min": 0, "max": 5, "default": 0.2, "unit": "s"},
        {"param_id": "sustain", "name": "Sustain", "min": 0, "max": 1, "default": 0.7, "unit": ""},
        {"param_id": "release", "name": "Release", "min": 0.001, "max": 8, "default": 0.3, "unit": "s"},
        {"param_id": "glide", "name": "Glide", "min": 0, "max": 0.5, "default": 0.0, "unit": "s"},
        {"param_id": "lfo_rate", "name": "LFO Rate", "min": 0.01, "max": 20, "default": 4.0, "unit": "Hz"},
        {"param_id": "lfo_to_pitch", "name": "LFO->Pitch", "min": -12, "max": 12, "default": 0.0, "unit": "st"},
        {"param_id": "lfo_to_cutoff", "name": "LFO->Cutoff", "min": -1, "max": 1, "default": 0.0, "unit": ""},
        {"param_id": "velocity_amt", "name": "Velocity Amount", "min": 0, "max": 1, "default": 0.5, "unit": ""},
        {"param_id": "master_db", "name": "Master", "min": -60, "max": 6, "default": -6, "unit": "dB"},
        {"param_id": "pan", "name": "Pan", "min": -1, "max": 1, "default": 0.0, "unit": ""},
    ]

    OSC_TYPES = [OSC_SINE, OSC_TRIANGLE, OSC_SAW, OSC_PULSE, OSC_NOISE]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        for p in self.PARAMS_SCHEMA:
            self._params[p["param_id"]] = float(p["default"])
        self._voices: List[SynthVoice] = []
        self._voice_counter = 0
        self._lfo_phase = 0.0
        self._sustained_channels: Dict[int, bool] = {}
        self._pitch_bend_semitones = 0.0

    def param_schema(self) -> List[Dict[str, object]]:
        return list(self.PARAMS_SCHEMA)

    def _osc(self, kind: str, freq: float, n: int, phase: float) -> np.ndarray:
        if kind == OSC_SINE:
            return osc_sine(freq, n, self.sr, phase)
        if kind == OSC_TRIANGLE:
            return osc_bl_triangle(freq, n, self.sr, phase)
        if kind == OSC_SAW:
            return osc_bl_saw(freq, n, self.sr, phase)
        if kind == OSC_PULSE:
            return osc_pulse(freq, n, self.sr, 0.5, phase)
        if kind == OSC_NOISE:
            return osc_noise(n, self._rng)
        return osc_sine(freq, n, self.sr, phase)

    def _steal(self) -> SynthVoice:
        # steal oldest voice
        v = min(self._voices, key=lambda v: v.start_sample)
        v.alive = False
        self._voices.remove(v)
        return v

    def note_on(self, midi: int, velocity: int, channel: int, sample: int) -> None:
        if velocity <= 0:
            self.note_off(midi, channel, sample)
            return
        if len(self._voices) >= self.MAX_VOICES:
            self._steal()
        freq = midi_to_freq(midi)
        env = ADSR(self.get_param("attack"), self.get_param("decay"),
                   self.get_param("sustain"), self.get_param("release"))
        v = SynthVoice(midi=midi, velocity=velocity / 127.0, channel=channel,
                       start_sample=sample, env=env, filter=StateVariableFilter(self.sr))
        v.glide_to_hz = freq
        # glide from last voice on this channel if glide > 0
        if self.get_param("glide") > 0 and self._voices:
            last = max(self._voices, key=lambda x: x.start_sample)
            v.glide_from_hz = last.glide_to_hz
            v.glide_samples = max(1, int(self.get_param("glide") * self.sr))
        else:
            v.glide_from_hz = freq
        self._voices.append(v)

    def note_off(self, midi: int, channel: int, sample: int) -> None:
        for v in self._voices:
            if v.midi == midi and v.channel == channel and not v.released:
                # if sustain pedal held, defer release
                if self._sustained_channels.get(channel, False):
                    v.release_at = sample  # mark pending
                else:
                    v.released = True
                    v.release_at = sample

    def control(self, cc: int, value: int, channel: int, sample: int) -> None:
        from ..midi.smf import CC_SUSTAIN
        if cc == CC_SUSTAIN:
            held = value >= 64
            self._sustained_channels[channel] = held
            if not held:
                # release deferred voices
                for v in self._voices:
                    if v.channel == channel and v.release_at >= 0 and not v.released:
                        v.released = True
                        v.release_at = sample

    def pitch_bend(self, value: int, channel: int, sample: int) -> None:
        # value 0..16383, centre 8192 -> +/-2 semitones default
        self._pitch_bend_semitones = ((value - 8192) / 8192.0) * 2.0

    def all_sound_off(self, sample: int) -> None:
        self._voices.clear()
        self._sustained_channels.clear()

    def reset(self) -> None:
        self._voices.clear()
        self._lfo_phase = 0.0
        self._rng = SeededRNG(self._seed)

    def active_voices(self) -> int:
        return len(self._voices)

    def _osc_index(self, idx: int) -> str:
        return self.OSC_TYPES[int(self.get_param(f"osc{idx}_type")) % len(self.OSC_TYPES)]

    def process_block(self, n: int) -> np.ndarray:
        out = np.zeros((self.channels, n), dtype=np.float64)
        if not self._voices:
            return out.astype(np.float32)
        # LFO for whole block
        lfo = lfo_render("sine", self.get_param("lfo_rate"), n, self.sr, self._lfo_phase)
        self._lfo_phase = (self._lfo_phase + n / self.sr * self.get_param("lfo_rate")) % 1.0
        master = db_to_gain(self.get_param("master_db"))
        pan = self.get_param("pan")
        gl = math.cos((pan + 1) * 0.25 * math.pi)
        gr = math.sin((pan + 1) * 0.25 * math.pi)
        remaining: List[SynthVoice] = []
        for v in self._voices:
            # determine release point if released
            gate_samples = max(0, (v.release_at - v.start_sample) if v.released else n)
            env_block = v.env.render(n, self.sr, min(gate_samples, n),
                                     release_frames=gate_samples if v.released else None)
            # glide
            if v.glide_samples > 0 and v.glide_pos < v.glide_samples:
                # linear glide in Hz (exponential would be more musical but linear is deterministic)
                gp = min(n, v.glide_samples - v.glide_pos)
                freqs = np.zeros(n, dtype=np.float64)
                for i in range(gp):
                    p = (v.glide_pos + i) / v.glide_samples
                    freqs[i] = v.glide_from_hz * (1 - p) + v.glide_to_hz * p
                freqs[gp:] = v.glide_to_hz
                v.glide_pos += gp
            else:
                freqs = np.full(n, v.glide_to_hz, dtype=np.float64)
            # pitch bend + LFO->pitch
            pb = self._pitch_bend_semitones + self.get_param("lfo_to_pitch") * lfo
            freqs_eff = freqs * (2.0 ** (pb / 12.0))
            # render oscillators sample-by-sample is expensive; render per-osc block via
            # phase accumulation using sine of integrated phase (works for sine/saw/tri/pulse
            # approximations). For correctness on sine we use direct; for others we use
            # the bandlimited osc with re-seeded phase each block (acceptable for offline).
            osc1 = self._render_osc(self._osc_index(1), freqs_eff, n, v.osc_phase,
                                    octave=int(self.get_param("osc1_octave")),
                                    detune_cents=self.get_param("osc1_detune"))
            osc2 = self._render_osc(self._osc_index(2), freqs_eff, n, v.osc_phase * 1.0,
                                    octave=int(self.get_param("osc2_octave")),
                                    detune_cents=self.get_param("osc2_detune"))
            noise = osc_noise(n, self._rng) if self.get_param("noise_mix") > 0 else np.zeros(n, dtype=np.float32)
            sig = (osc1 * self.get_param("osc1_mix") +
                   osc2 * self.get_param("osc2_mix") +
                   noise * self.get_param("noise_mix"))
            # filter with env-following cutoff
            base_cut = self.get_param("filter_cutoff")
            reso = self.get_param("filter_reso")
            env_amt = self.get_param("filter_env_amt")
            lfo_cut = self.get_param("lfo_to_cutoff") * lfo
            cut_block = base_cut * (2 ** ((env_block * env_amt) + lfo_cut))
            filtered = self._filter_block(v.filter, sig, cut_block, reso)
            # velocity
            vel_amt = self.get_param("velocity_amt")
            amp = (1 - vel_amt) + vel_amt * v.velocity
            voice_audio = filtered * env_block * amp
            # accumulate stereo (constant-power pan per voice slightly varied)
            out[0] += voice_audio * gl
            out[1] += voice_audio * gr
            # advance osc phase by integrated phase
            v.osc_phase = (v.osc_phase + 2 * math.pi * freqs_eff[-1] * n / self.sr) % (2 * math.pi)
            # check alive
            if v.released and np.all(env_block[-32:] == 0):
                v.alive = False
            else:
                remaining.append(v)
        self._voices = remaining
        out *= master
        return out.astype(np.float32)

    def _render_osc(self, kind: str, freqs: np.ndarray, n: int, phase: float,
                    octave: int = 0, detune_cents: float = 0.0) -> np.ndarray:
        if kind == OSC_NOISE:
            return osc_noise(n, self._rng)
        # apply octave + detune
        mult = (2.0 ** octave) * (2.0 ** (detune_cents / 1200.0))
        f = freqs * mult
        # for slowly-varying freq we render via per-sample phase integration
        # to keep it bandlimited-ish we use a PolyBLEP-style approximation:
        # sine via integrated phase, saw/tri/square derived from sine sums.
        # For determinism and simplicity we use a per-sample BLIT-free approach:
        phase_acc = phase
        out = np.zeros(n, dtype=np.float64)
        for i in range(n):
            ph = phase_acc
            if kind == OSC_SINE:
                out[i] = math.sin(ph)
            elif kind == OSC_SAW:
                # naive saw with 1-pole BLIT correction skipped for offline simplicity
                ph_n = (ph / (2 * math.pi)) % 1.0
                out[i] = 2 * ph_n - 1
            elif kind == OSC_TRIANGLE:
                ph_n = (ph / (2 * math.pi)) % 1.0
                out[i] = 2 * abs(2 * ph_n - 1) - 1
            elif kind == OSC_PULSE:
                ph_n = (ph / (2 * math.pi)) % 1.0
                out[i] = 1.0 if ph_n < 0.5 else -1.0
            phase_acc = (phase_acc + 2 * math.pi * f[i] / self.sr) % (2 * math.pi * (1 << 30))
        return out.astype(np.float32)

    def _filter_block(self, svf: Optional[StateVariableFilter], x: np.ndarray,
                      cutoff_block: np.ndarray, reso: float) -> np.ndarray:
        if svf is None:
            return x
        out = np.empty_like(x)
        s1, s2 = svf.s1, svf.s2
        for i in range(x.shape[0]):
            f = float(np.clip(cutoff_block[i], 10.0, self.sr * 0.49))
            t = 1.0 / self.sr
            wa = (2.0 / t) * math.tan(2 * math.pi * f * t / 2.0)
            g = wa * t / 2.0
            k = 1.0 / float(np.clip(reso, 0.1, 20.0))
            v0 = float(x[i])
            v1 = (v0 - k * s1 - s2) / (1.0 + g * (g + k))
            v2 = g * v1 + s2
            s1 = g * v1 + v1 + s1
            s2 = v2 + g * v1
            tiny = 1e-30
            if abs(s1) < tiny: s1 = 0.0
            if abs(s2) < tiny: s2 = 0.0
            out[i] = v2
        svf.s1 = s1
        svf.s2 = s2
        return out


# --------------------------------------------------------------------------
# Sampler
# --------------------------------------------------------------------------

@dataclass
class SamplerVoice:
    midi: int
    velocity: float
    channel: int
    start_sample: int
    pos: float = 0.0
    env: ADSR = field(default_factory=ADSR)
    released: bool = False
    release_at: int = -1
    alive: bool = True
    gain: float = 1.0
    pan: float = 0.0


@dataclass
class SampleZone:
    """A multisample zone: key range -> audio buffer + root key."""
    id: str
    lo_key: int = 0
    hi_key: int = 127
    root_key: int = 60
    audio: Optional[np.ndarray] = None    # (channels, n) float32
    sample_rate: int = 48000
    start_frame: int = 0
    end_frame: int = -1
    loop_start: int = -1
    loop_end: int = -1
    reverse: bool = False
    gain_db: float = 0.0
    pan: float = 0.0


class Sampler(Instrument):
    INST_ID = "INST-SMP"
    INST_NAME = "Sampler"
    MAX_VOICES = 64

    PARAMS_SCHEMA = [
        {"param_id": "attack", "name": "Attack", "min": 0, "max": 5, "default": 0.001, "unit": "s"},
        {"param_id": "decay", "name": "Decay", "min": 0, "max": 5, "default": 0.1, "unit": "s"},
        {"param_id": "sustain", "name": "Sustain", "min": 0, "max": 1, "default": 1.0, "unit": ""},
        {"param_id": "release", "name": "Release", "min": 0.001, "max": 8, "default": 0.2, "unit": "s"},
        {"param_id": "filter_cutoff", "name": "Filter Cutoff", "min": 20, "max": 20000, "default": 20000, "unit": "Hz"},
        {"param_id": "filter_reso", "name": "Filter Reso", "min": 0.1, "max": 20, "default": 0.707, "unit": ""},
        {"param_id": "master_db", "name": "Master", "min": -60, "max": 6, "default": -3, "unit": "dB"},
        {"param_id": "interpolation", "name": "Interpolation", "min": 0, "max": 2, "default": 1, "unit": ""},
    ]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        for p in self.PARAMS_SCHEMA:
            self._params[p["param_id"]] = float(p["default"])
        self._zones: List[SampleZone] = []
        self._voices: List[SamplerVoice] = []
        self._sustained: Dict[int, bool] = {}

    def param_schema(self) -> List[Dict[str, object]]:
        return list(self.PARAMS_SCHEMA)

    def add_zone(self, zone: SampleZone) -> None:
        if zone.audio is None:
            raise ValueError("zone audio required")
        if zone.audio.ndim == 1:
            zone.audio = np.stack([zone.audio, zone.audio], axis=0)
        self._zones.append(zone)

    def _find_zone(self, midi: int) -> Optional[SampleZone]:
        for z in self._zones:
            if z.lo_key <= midi <= z.hi_key:
                return z
        return None

    def note_on(self, midi: int, velocity: int, channel: int, sample: int) -> None:
        if velocity <= 0:
            self.note_off(midi, channel, sample)
            return
        z = self._find_zone(midi)
        if z is None:
            return
        if len(self._voices) >= self.MAX_VOICES:
            self._steal()
        env = ADSR(self.get_param("attack"), self.get_param("decay"),
                   self.get_param("sustain"), self.get_param("release"))
        v = SamplerVoice(midi=midi, velocity=velocity / 127.0, channel=channel,
                         start_sample=sample, env=env,
                         gain=db_to_gain(z.gain_db) * (velocity / 127.0),
                         pan=z.pan)
        v.pos = float(z.start_frame if z.start_frame >= 0 else 0)
        v._zone = z  # type: ignore[attr-defined]
        self._voices.append(v)

    def _steal(self) -> None:
        if self._voices:
            v = min(self._voices, key=lambda v: v.start_sample)
            v.alive = False
            self._voices.remove(v)

    def note_off(self, midi: int, channel: int, sample: int) -> None:
        for v in self._voices:
            if v.midi == midi and v.channel == channel and not v.released:
                if self._sustained.get(channel, False):
                    v.release_at = sample
                else:
                    v.released = True
                    v.release_at = sample

    def control(self, cc: int, value: int, channel: int, sample: int) -> None:
        from ..midi.smf import CC_SUSTAIN
        if cc == CC_SUSTAIN:
            held = value >= 64
            self._sustained[channel] = held
            if not held:
                for v in self._voices:
                    if v.channel == channel and v.release_at >= 0 and not v.released:
                        v.released = True
                        v.release_at = sample

    def all_sound_off(self, sample: int) -> None:
        self._voices.clear()
        self._sustained.clear()

    def reset(self) -> None:
        self._voices.clear()
        self._sustained.clear()

    def active_voices(self) -> int:
        return len(self._voices)

    def process_block(self, n: int) -> np.ndarray:
        out = np.zeros((self.channels, n), dtype=np.float64)
        if not self._voices:
            return out.astype(np.float32)
        master = db_to_gain(self.get_param("master_db"))
        remaining: List[SamplerVoice] = []
        for v in self._voices:
            z: SampleZone = getattr(v, "_zone", None)
            if z is None:
                continue
            audio = z.audio
            sr_ratio = z.sample_rate / self.sr
            # pitch shift by semitone difference
            semis = v.midi - z.root_key
            pitch_mult = (2.0 ** (semis / 12.0)) * sr_ratio
            # env
            gate_samples = max(0, (v.release_at - v.start_sample) if v.released else n)
            env_block = v.env.render(n, self.sr, min(gate_samples, n),
                                     release_frames=gate_samples if v.released else None)
            # render samples
            voice = np.zeros((self.channels, n), dtype=np.float64)
            interp = int(self.get_param("interpolation"))
            pos = v.pos
            length = audio.shape[1] if z.end_frame < 0 else min(z.end_frame, audio.shape[1])
            loop = z.loop_start >= 0 and z.loop_end > z.loop_start
            for i in range(n):
                if pos >= length:
                    if loop:
                        pos = float(z.loop_start)
                    else:
                        # voice finished (env tail may continue)
                        voice[:, i] = 0.0
                        continue
                if interp == 0:  # no interpolation
                    idx = int(pos) % audio.shape[1]
                    voice[:, i] = audio[:, idx]
                else:  # linear
                    idx0 = int(pos)
                    idx1 = idx0 + 1
                    frac = pos - idx0
                    if idx0 >= length:
                        voice[:, i] = 0.0
                        continue
                    if idx1 >= length:
                        idx1 = idx0
                    a = audio[:, idx0]
                    b = audio[:, idx1]
                    voice[:, i] = a * (1 - frac) + b * frac
                pos += pitch_mult
            v.pos = pos
            voice *= env_block * v.gain
            out += voice
            if v.released and np.all(env_block[-64:] == 0):
                v.alive = False
            else:
                remaining.append(v)
        self._voices = remaining
        out *= master
        return out.astype(np.float32)


# --------------------------------------------------------------------------
# Drum rack
# --------------------------------------------------------------------------

@dataclass
class DrumPad:
    pad_index: int                  # 0..15 (or more)
    name: str
    audio: Optional[np.ndarray] = None
    gain_db: float = 0.0
    pan: float = 0.0
    pitch_semitones: float = 0.0
    choke_group: int = 0            # 0 = none
    midi_note: int = 36             # default GM kick
    output_track_id: Optional[str] = None


class DrumRack(Instrument):
    INST_ID = "INST-DRM"
    INST_NAME = "Drum Rack"
    MAX_VOICES = 32

    PARAMS_SCHEMA = [
        {"param_id": "master_db", "name": "Master", "min": -60, "max": 6, "default": -3, "unit": "dB"},
    ]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        for p in self.PARAMS_SCHEMA:
            self._params[p["param_id"]] = float(p["default"])
        self._pads: Dict[int, DrumPad] = {}
        self._voices: List[Tuple[DrumPad, float, int, int]] = []  # (pad, pos, start_sample, channel)
        self._one_shot = True

    def param_schema(self) -> List[Dict[str, object]]:
        return list(self.PARAMS_SCHEMA)

    def set_pad(self, pad: DrumPad) -> None:
        if pad.audio is not None and pad.audio.ndim == 1:
            pad.audio = np.stack([pad.audio, pad.audio], axis=0)
        self._pads[pad.pad_index] = pad

    def pad_for_note(self, midi: int) -> Optional[DrumPad]:
        for p in self._pads.values():
            if p.midi_note == midi:
                return p
        return None

    def note_on(self, midi: int, velocity: int, channel: int, sample: int) -> None:
        pad = self.pad_for_note(midi)
        if pad is None or pad.audio is None:
            return
        # choke group: kill other voices on same choke
        if pad.choke_group > 0:
            self._voices = [v for v in self._voices if v[0].choke_group != pad.choke_group]
        if len(self._voices) >= self.MAX_VOICES:
            self._voices.pop(0)
        self._voices.append((pad, 0.0, sample, channel))

    def note_off(self, midi: int, channel: int, sample: int) -> None:
        # one-shot drums ignore note-off
        pass

    def all_sound_off(self, sample: int) -> None:
        self._voices.clear()

    def reset(self) -> None:
        self._voices.clear()

    def active_voices(self) -> int:
        return len(self._voices)

    def process_block(self, n: int) -> np.ndarray:
        out = np.zeros((self.channels, n), dtype=np.float64)
        if not self._voices:
            return out.astype(np.float32)
        master = db_to_gain(self.get_param("master_db"))
        remaining = []
        for pad, pos, start_sample, channel in self._voices:
            audio = pad.audio
            semis = pad.pitch_semitones
            pitch_mult = 2.0 ** (semis / 12.0)
            length = audio.shape[1]
            end = min(int(pos) + int(n * pitch_mult), length)
            take_n = max(0, int((end - int(pos)) / pitch_mult))
            if take_n <= 0:
                continue
            # render
            idx = np.arange(int(pos), end)
            if idx.shape[0] == 0:
                continue
            src = audio[:, np.clip(idx, 0, length - 1)]
            # gain + pan
            g = db_to_gain(pad.gain_db) * master
            gl = math.cos((pad.pan + 1) * 0.25 * math.pi) * g
            gr = math.sin((pad.pan + 1) * 0.25 * math.pi) * g
            placed = src[:, :take_n]
            out[0, :take_n] += placed[0] * gl if placed.shape[0] > 0 else 0
            out[1, :take_n] += (placed[1] if placed.shape[0] > 1 else placed[0]) * gr
            new_pos = end
            if new_pos < length:
                remaining.append((pad, float(new_pos), start_sample, channel))
        self._voices = remaining
        return out.astype(np.float32)


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------

INSTRUMENT_REGISTRY = {
    SubtractiveSynth.INST_ID: SubtractiveSynth,
    Sampler.INST_ID: Sampler,
    DrumRack.INST_ID: DrumRack,
}


def instantiate(inst_id: str, sr: float, channels: int = 2) -> Instrument:
    if inst_id not in INSTRUMENT_REGISTRY:
        raise KeyError(inst_id)
    return INSTRUMENT_REGISTRY[inst_id](sr, channels)


def list_instruments() -> List[Dict[str, str]]:
    return [{"inst_id": k, "name": v.INST_NAME} for k, v in INSTRUMENT_REGISTRY.items()]


__all__ = [
    "Instrument", "SubtractiveSynth", "Sampler", "DrumRack", "DrumPad", "SampleZone",
    "SynthVoice", "SamplerVoice", "INSTRUMENT_REGISTRY", "instantiate", "list_instruments",
    "OSC_SINE", "OSC_TRIANGLE", "OSC_SAW", "OSC_PULSE", "OSC_NOISE",
]
