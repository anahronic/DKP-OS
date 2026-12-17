// dsp/instruments.cpp (DKP-DEV-011-R1, R1-INST) — native instruments: polyphonic subtractive synth, sampler and
// 16-pad drum rack. Sample-accurate MIDI (events split the block), no allocation in process().
// Envelopes: linear attack to 1, linear decay to sustain, linear release to 0 from the current level.
// Oscillators: PolyBLEP saw/pulse, triangle = leaky-integrated PolyBLEP square, sine. Pitch bend +-2 semitones.
#include "dkpas/graph.h"
#include "dkpas/params.h"
#include "dkpas/processors.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <numbers>
#include <string>

namespace dkpas {

static constexpr double TWO_PI = 2.0 * std::numbers::pi;
static inline bool okf(float v) { return std::isfinite(v); }

// ---------------- envelope ----------------
struct Env {
    enum Stage : std::uint8_t { OFF, ATT, DEC, SUS, REL };
    Stage st = OFF;
    double v = 0.0, rel_step = 0.0;
    void gate_on() { st = ATT; }
    void gate_off(double r_samples) { if (st != OFF) { st = REL; rel_step = v / std::max(1.0, r_samples); } }
    inline double tick(double a_s, double d_s, double s) {
        switch (st) {
            case ATT: v += 1.0 / std::max(1.0, a_s); if (v >= 1.0) { v = 1.0; st = DEC; } break;
            case DEC: v -= (1.0 - s) / std::max(1.0, d_s); if (v <= s) { v = s; st = SUS; } break;
            case SUS: v = s; break;
            case REL: v -= rel_step; if (v <= 0.0) { v = 0.0; st = OFF; } break;
            default: break;
        }
        return v;
    }
};

// ---------------- SVF (per voice) ----------------
struct Svf {
    double ic1 = 0, ic2 = 0;
    void reset() { ic1 = ic2 = 0; }
    inline double tick(double x, double fc, double q, int mode, double sr) {
        fc = std::clamp(fc, 10.0, 0.49 * sr);
        const double g = std::tan(std::numbers::pi * fc / sr), k = 1.0 / q;
        const double a1 = 1.0 / (1.0 + g * (g + k)), a2 = g * a1, a3 = g * a2;
        const double v3 = x - ic2, v1 = a1 * ic1 + a2 * v3, v2 = ic2 + a2 * ic1 + a3 * v3;
        ic1 = 2 * v1 - ic1; ic2 = 2 * v2 - ic2;
        return mode == 1 ? x - k * v1 - v2 : mode == 2 ? v1 : v2;
    }
};

static inline double poly_blep(double t, double dt) {
    if (t < dt) { t /= dt; return t + t - t * t - 1.0; }
    if (t > 1.0 - dt) { t = (t - 1.0) / dt; return t * t + t + t + 1.0; }
    return 0.0;
}

struct Osc {
    double ph = 0.0, tri = -1.0;   // triangle starts at its minimum with phase 0 (no DC offset)
    void reset(double phase0 = 0.0) { ph = phase0; tri = -1.0; }
    inline double tick(int wave, double f, double sr, double pw) {
        const double dt = std::clamp(f / sr, 0.0, 0.49);
        double y;
        switch (wave) {
            case 0: y = std::sin(TWO_PI * ph); break;
            case 2: y = 2.0 * ph - 1.0 - poly_blep(ph, dt); break;
            case 1:
            case 3: {
                double sq = ph < pw ? 1.0 : -1.0;
                sq += poly_blep(ph, dt);
                double t2 = ph - pw; if (t2 < 0) t2 += 1.0;
                sq -= poly_blep(t2, dt);
                if (wave == 3) { y = sq; break; }
                tri = dt * sq * 4.0 + (1.0 - dt * 0.05) * tri;   // leaky integrator of a 50% square
                y = tri;
                break;
            }
            default: y = 0.0;
        }
        ph += dt; if (ph >= 1.0) ph -= 1.0;
        return y;
    }
};

// Common MIDI state: sustain pedal, pitch bend, mod wheel.
struct MidiState {
    bool sustain = false;
    double bend_semi = 0.0;   // +-2
    double mod = 0.0;         // 0..1
};

// ---------------- synth ----------------
struct SynthProc : Processor {
    // Parameters mirror the project model (INST-SUB): two oscillators (wave, octave, detune, level), noise,
    // low-pass/high-pass/band-pass SVF with envelope and LFO modulation in octaves, ADSR, glide, LFO to pitch
    // (semitones), velocity amount, output level (dB) and pan. Waves: 0 sine, 1 triangle, 2 saw, 3 pulse, 4 noise.
    static constexpr int MAXV = 32;
    struct Voice {
        bool active = false, held = false, sustained = false;
        std::uint8_t note = 0, chn = 0;
        double vel = 1.0, freq = 0.0, target = 0.0, pan = 0.0;
        std::uint64_t age = 0;
        Osc o1, o2;
        Env amp;
        Svf f;
        std::uint32_t noise = 22222;
    };
    std::array<Voice, MAXV> v{};
    std::array<float, MAX_PARAMS> p{};
    std::array<bool, MAX_PARAMS> known{};
    MidiState ms;
    double sr = 48000.0, lfo_ph = 0.0, last_freq = 0.0;
    std::uint64_t counter = 0;
    std::uint32_t next_pan = 0;
    BlockMeter m;
    SynthProc() {
        auto d = [&](std::uint32_t id, float val) { p[id] = val; known[id] = true; };
        d(DKPAS_P_SYN_OSC1_WAVE, 2); d(DKPAS_P_SYN_OSC1_OCT, 0); d(DKPAS_P_SYN_OSC1_DETUNE, 0); d(DKPAS_P_SYN_OSC1_MIX, 0.7f);
        d(DKPAS_P_SYN_OSC2_WAVE, 0); d(DKPAS_P_SYN_OSC2_OCT, 0); d(DKPAS_P_SYN_OSC2_DETUNE, 7); d(DKPAS_P_SYN_OSC2_MIX, 0.3f);
        d(DKPAS_P_SYN_NOISE, 0); d(DKPAS_P_SYN_CUTOFF, 4000); d(DKPAS_P_SYN_RES, 1.0f); d(DKPAS_P_SYN_FENV, 0.3f);
        d(DKPAS_P_SYN_A, 0.01f); d(DKPAS_P_SYN_D, 0.2f); d(DKPAS_P_SYN_S, 0.7f); d(DKPAS_P_SYN_R, 0.3f);
        d(DKPAS_P_SYN_GLIDE, 0); d(DKPAS_P_SYN_LFO_RATE, 4); d(DKPAS_P_SYN_LFO_PITCH, 0); d(DKPAS_P_SYN_LFO_CUTOFF, 0);
        d(DKPAS_P_SYN_VEL, 0.5f); d(DKPAS_P_SYN_LEVEL_DB, -6); d(DKPAS_P_SYN_PAN, 0); d(DKPAS_P_SYN_PW, 0.5f);
        d(DKPAS_P_SYN_FMODE, 0); d(DKPAS_P_SYN_TUNE, 440); d(DKPAS_P_SYN_POLY, 16); d(DKPAS_P_SYN_SPREAD, 0);
    }
    bool is_source() const override { return true; }
    bool wants_midi() const override { return true; }
    bool prepare(double s, std::uint32_t, std::uint32_t) override { sr = s; return true; }
    bool param_ok(std::uint32_t id, float x) const override {
        if (id >= MAX_PARAMS || !known[id] || !okf(x)) return false;
        auto integer = [&](float lo, float hi) { return x >= lo && x <= hi && x == std::floor(x); };
        switch (id) {
            case DKPAS_P_SYN_OSC1_WAVE: case DKPAS_P_SYN_OSC2_WAVE: return integer(0, 4);
            case DKPAS_P_SYN_OSC1_OCT: case DKPAS_P_SYN_OSC2_OCT: return integer(-3, 3);
            case DKPAS_P_SYN_OSC1_DETUNE: case DKPAS_P_SYN_OSC2_DETUNE: return x >= -100 && x <= 100;
            case DKPAS_P_SYN_OSC1_MIX: case DKPAS_P_SYN_OSC2_MIX: case DKPAS_P_SYN_NOISE: case DKPAS_P_SYN_S:
            case DKPAS_P_SYN_VEL: case DKPAS_P_SYN_SPREAD: return x >= 0 && x <= 1;
            case DKPAS_P_SYN_CUTOFF: return x >= 20 && x <= 24000;
            case DKPAS_P_SYN_RES: return x >= 0.1f && x <= 20;
            case DKPAS_P_SYN_FENV: case DKPAS_P_SYN_LFO_CUTOFF: return x >= -8 && x <= 8;
            case DKPAS_P_SYN_A: case DKPAS_P_SYN_D: case DKPAS_P_SYN_R: return x >= 0 && x <= 20;
            case DKPAS_P_SYN_GLIDE: return x >= 0 && x <= 5;
            case DKPAS_P_SYN_LFO_RATE: return x >= 0.01f && x <= 50;
            case DKPAS_P_SYN_LFO_PITCH: return x >= -24 && x <= 24;
            case DKPAS_P_SYN_LEVEL_DB: return x >= -96 && x <= 12;
            case DKPAS_P_SYN_PAN: return x >= -1 && x <= 1;
            case DKPAS_P_SYN_PW: return x >= 0.05f && x <= 0.95f;
            case DKPAS_P_SYN_FMODE: return integer(0, 2);
            case DKPAS_P_SYN_TUNE: return x >= 400 && x <= 480;
            case DKPAS_P_SYN_POLY: return integer(1, MAXV);
            default: return false;
        }
    }
    void set_param(std::uint32_t id, float x) override { if (id < MAX_PARAMS) p[id] = x; }
    float get_param(std::uint32_t id) const override { return id < MAX_PARAMS ? p[id] : 0.0f; }
    bool meter(float* o) const override { m.read(o); return true; }
    void reset() override { for (auto& x : v) x = Voice{}; ms = MidiState{}; lfo_ph = 0; }
    void reposition(std::int64_t) override { all_off(false); }
    double note_freq(int note) const { return p[DKPAS_P_SYN_TUNE] * std::pow(2.0, (note - 69) / 12.0); }
    void all_off(bool hard) {
        for (auto& x : v) {
            if (!x.active) continue;
            if (hard) x = Voice{};
            else { x.held = false; x.sustained = false; x.amp.gate_off(p[DKPAS_P_SYN_R] * sr); }
        }
    }
    void note_on(std::uint8_t note, std::uint8_t vel, std::uint8_t chn) {
        const int poly = (int)p[DKPAS_P_SYN_POLY];
        int slot = -1;
        for (int i = 0; i < poly && slot < 0; ++i) if (!v[i].active) slot = i;
        if (slot < 0) {                                    // steal: quietest releasing voice, else the oldest
            double best = 2.0; std::uint64_t oldest = ~0ull;
            for (int i = 0; i < poly; ++i)
                if (v[i].amp.st == Env::REL && v[i].amp.v < best) { best = v[i].amp.v; slot = i; }
            if (slot < 0)
                for (int i = 0; i < poly; ++i) if (v[i].age < oldest) { oldest = v[i].age; slot = i; }
        }
        Voice& x = v[slot];
        const double f = note_freq(note);
        const bool glide = p[DKPAS_P_SYN_GLIDE] > 0 && last_freq > 0;
        x = Voice{};
        x.active = true; x.held = true; x.note = note; x.chn = chn;
        const double vs = p[DKPAS_P_SYN_VEL];
        x.vel = (1.0 - vs) + vs * (vel / 127.0);
        x.target = f; x.freq = glide ? last_freq : f;
        x.age = ++counter;
        x.noise = 0x9E3779B9u ^ (std::uint32_t)(note * 2654435761u) ^ (std::uint32_t)counter;
        const double spread = p[DKPAS_P_SYN_SPREAD];
        x.pan = spread * ((next_pan++ & 1) ? 0.5 : -0.5);
        x.amp.gate_on();
        last_freq = f;
    }
    void note_off(std::uint8_t note, std::uint8_t chn) {
        for (auto& x : v)
            if (x.active && x.held && x.note == note && x.chn == chn) {
                x.held = false;
                if (ms.sustain) x.sustained = true; else x.amp.gate_off(p[DKPAS_P_SYN_R] * sr);
            }
    }
    void event(const MidiEvent& e) {
        switch (e.kind) {
            case MidiKind::NoteOn: if (e.data2 > 0) note_on(e.data1, e.data2, e.channel); else note_off(e.data1, e.channel); break;
            case MidiKind::NoteOff: note_off(e.data1, e.channel); break;
            case MidiKind::CC:
                if (e.data1 == 64) {
                    ms.sustain = e.data2 >= 64;
                    if (!ms.sustain)
                        for (auto& x : v) if (x.active && x.sustained) { x.sustained = false; x.amp.gate_off(p[DKPAS_P_SYN_R] * sr); }
                } else if (e.data1 == 1) ms.mod = e.data2 / 127.0;
                else if (e.data1 == 120) all_off(true);
                else if (e.data1 == 123) all_off(false);
                break;
            case MidiKind::PitchBend: ms.bend_semi = 2.0 * (((int)e.data2 << 7 | e.data1) - 8192) / 8192.0; break;
            case MidiKind::AllNotesOff: all_off(false); break;
            default: break;
        }
    }
    inline double osc(Osc& o, int wave, double f, double pw, std::uint32_t& rng) {
        if (wave == 4) { rng = rng * 1664525u + 1013904223u; return (double)(rng >> 8) / 8388608.0 - 1.0; }
        return o.tick(wave, f, sr, pw);
    }
    void render(ProcessContext& c, std::uint32_t a, std::uint32_t b) {
        const int w1 = (int)p[DKPAS_P_SYN_OSC1_WAVE], w2 = (int)p[DKPAS_P_SYN_OSC2_WAVE];
        const double m1 = std::pow(2.0, p[DKPAS_P_SYN_OSC1_OCT] + p[DKPAS_P_SYN_OSC1_DETUNE] / 1200.0);
        const double m2 = std::pow(2.0, p[DKPAS_P_SYN_OSC2_OCT] + p[DKPAS_P_SYN_OSC2_DETUNE] / 1200.0);
        const double l1 = p[DKPAS_P_SYN_OSC1_MIX], l2 = p[DKPAS_P_SYN_OSC2_MIX], noise = p[DKPAS_P_SYN_NOISE];
        const double pw = p[DKPAS_P_SYN_PW];
        const double as = p[DKPAS_P_SYN_A] * sr, ds = p[DKPAS_P_SYN_D] * sr, sl = p[DKPAS_P_SYN_S];
        const int fm = (int)p[DKPAS_P_SYN_FMODE];
        const double fc0 = p[DKPAS_P_SYN_CUTOFF], q = p[DKPAS_P_SYN_RES], fenv = p[DKPAS_P_SYN_FENV];
        const double lrate = p[DKPAS_P_SYN_LFO_RATE], lpitch = p[DKPAS_P_SYN_LFO_PITCH] + ms.mod * 0.5;
        const double lcut = p[DKPAS_P_SYN_LFO_CUTOFF];
        const double level = std::pow(10.0, p[DKPAS_P_SYN_LEVEL_DB] / 20.0);
        // glide time = time to reach the new pitch (99 %): exponential approach in the log-frequency domain
        const double gk = p[DKPAS_P_SYN_GLIDE] > 0 ? std::exp(-4.6 / (p[DKPAS_P_SYN_GLIDE] * sr)) : 0.0;
        const double pan = p[DKPAS_P_SYN_PAN];
        for (std::uint32_t i = a; i < b; ++i) {
            const double lfo = std::sin(TWO_PI * lfo_ph);
            lfo_ph += lrate / sr; if (lfo_ph >= 1.0) lfo_ph -= 1.0;
            const double pmul = std::pow(2.0, (ms.bend_semi + lfo * lpitch) / 12.0);
            double outL = 0.0, outR = 0.0;
            for (auto& x : v) {
                if (!x.active) continue;
                x.freq = gk > 0 ? x.target * std::pow(x.freq / x.target, gk) : x.target;
                const double f = x.freq * pmul;
                double s = 0.0;
                if (l1 > 0) s += l1 * osc(x.o1, w1, f * m1, pw, x.noise);
                if (l2 > 0) s += l2 * osc(x.o2, w2, f * m2, pw, x.noise);
                if (noise > 0) { x.noise = x.noise * 1664525u + 1013904223u; s += noise * ((double)(x.noise >> 8) / 8388608.0 - 1.0); }
                const double e = x.amp.tick(as, ds, sl);
                if (x.amp.st == Env::OFF) { x.active = false; continue; }
                s = x.f.tick(s, fc0 * std::pow(2.0, fenv * e + lcut * lfo), q, fm, sr);
                s *= e * x.vel * level;
                const double vp = std::clamp(pan + x.pan, -1.0, 1.0);
                if (vp == 0.0) { outL += s; outR += s; }
                else {
                    const double ang = (vp + 1.0) * 0.25 * std::numbers::pi;
                    outL += s * std::cos(ang) * std::numbers::sqrt2; outR += s * std::sin(ang) * std::numbers::sqrt2;
                }
            }
            c.out[0][i] += (float)outL;
            if (c.channels >= 2) c.out[1][i] += (float)outR;
        }
    }
    void process(ProcessContext& c) override {
        std::uint32_t at = 0;
        for (std::uint32_t e = 0; e < c.n_events; ++e) {
            const std::uint32_t off = (std::uint32_t)std::clamp<std::int64_t>(c.events[e].sample, 0, c.n);
            if (off > at) { render(c, at, off); at = off; }
            event(c.events[e].ev);
        }
        if (at < c.n) render(c, at, c.n);
        m.update(c.out, c.channels, c.n);
    }
};

// ---------------- shared sample voice ----------------
static inline float sample_at(const Asset& a, std::uint32_t ch, double pos, bool cubic) {
    const std::int64_t i = (std::int64_t)std::floor(pos);
    const double fr = pos - (double)i;
    const float* d = a.chan(std::min(ch, a.channels - 1));
    const std::int64_t n = (std::int64_t)a.frames;
    auto at = [&](std::int64_t k) -> double { return (k >= 0 && k < n) ? d[k] : 0.0; };
    if (!cubic) return (float)(at(i) * (1.0 - fr) + at(i + 1) * fr);
    const double y0 = at(i - 1), y1 = at(i), y2 = at(i + 1), y3 = at(i + 2);   // Catmull-Rom (Hermite)
    const double c1 = 0.5 * (y2 - y0), c2 = y0 - 2.5 * y1 + 2.0 * y2 - 0.5 * y3, c3 = 0.5 * (y3 - y0) + 1.5 * (y1 - y2);
    return (float)(((c3 * fr + c2) * fr + c1) * fr + y1);
}

// ---------------- sampler ----------------
struct SamplerProc : Processor, SampleHost {
    static constexpr int MAXZ = 32, MAXV = 32;
    struct Zone { AssetRef a; std::uint8_t root = 60, lo = 0, hi = 127, vlo = 0, vhi = 127; };
    struct Voice {
        bool active = false, held = false, sustained = false;
        std::uint8_t note = 0, chn = 0;
        int zone = -1; double pos = 0.0, step = 1.0, vel = 1.0; std::uint64_t age = 0;
        Env amp; Svf f[2];
    };
    std::array<Zone, MAXZ> zones{};
    std::array<Voice, MAXV> v{};
    std::array<float, MAX_PARAMS> p{};
    std::array<bool, MAX_PARAMS> known{};
    MidiState ms;
    double sr = 48000.0;
    std::uint64_t counter = 0;
    BlockMeter m;
    SamplerProc() {
        auto d = [&](std::uint32_t id, float val) { p[id] = val; known[id] = true; };
        d(DKPAS_P_SMP_ROOT, 60); d(DKPAS_P_SMP_START, 0); d(DKPAS_P_SMP_END, 0); d(DKPAS_P_SMP_LOOP, 0);
        d(DKPAS_P_SMP_LOOP_START, 0); d(DKPAS_P_SMP_LOOP_END, 0); d(DKPAS_P_SMP_REVERSE, 0);
        d(DKPAS_P_SMP_A, 0.001f); d(DKPAS_P_SMP_D, 0.0f); d(DKPAS_P_SMP_S, 1.0f); d(DKPAS_P_SMP_R, 0.05f);
        d(DKPAS_P_SMP_CUTOFF, 20000); d(DKPAS_P_SMP_RES, 0.7071f); d(DKPAS_P_SMP_TUNE, 0); d(DKPAS_P_SMP_VEL, 1);
        d(DKPAS_P_SMP_LEVEL_DB, -3); d(DKPAS_P_SMP_POLY, 16); d(DKPAS_P_SMP_INTERP, 1);
    }
    bool is_source() const override { return true; }
    bool wants_midi() const override { return true; }
    bool prepare(double s, std::uint32_t, std::uint32_t) override { sr = s; return true; }
    bool set_sample(std::uint32_t slot, AssetRef a, std::uint8_t root, std::uint8_t lo, std::uint8_t hi,
                    std::uint8_t vlo, std::uint8_t vhi) override {
        if (slot >= MAXZ || !a || a->frames == 0 || root > 127 || lo > hi || hi > 127 || vlo > vhi || vhi > 127) return false;
        zones[slot] = Zone{std::move(a), root, lo, hi, vlo, vhi};
        return true;
    }
    bool param_ok(std::uint32_t id, float x) const override {
        if (id >= MAX_PARAMS || !known[id] || !okf(x)) return false;
        switch (id) {
            case DKPAS_P_SMP_ROOT: return x >= 0 && x <= 127;
            case DKPAS_P_SMP_START: case DKPAS_P_SMP_END: case DKPAS_P_SMP_LOOP_START: case DKPAS_P_SMP_LOOP_END:
                return x >= 0 && x <= 4.0e9f;
            case DKPAS_P_SMP_LOOP: case DKPAS_P_SMP_REVERSE: return x == 0 || x == 1;
            case DKPAS_P_SMP_INTERP: return x == 0 || x == 1 || x == 2;
            case DKPAS_P_SMP_A: case DKPAS_P_SMP_D: case DKPAS_P_SMP_R: return x >= 0 && x <= 20;
            case DKPAS_P_SMP_S: case DKPAS_P_SMP_VEL: return x >= 0 && x <= 1;
            case DKPAS_P_SMP_CUTOFF: return x >= 20 && x <= 24000;
            case DKPAS_P_SMP_RES: return x >= 0.1f && x <= 20;
            case DKPAS_P_SMP_TUNE: return x >= -48 && x <= 48;
            case DKPAS_P_SMP_LEVEL_DB: return x >= -96 && x <= 12;
            case DKPAS_P_SMP_POLY: return x >= 1 && x <= MAXV && x == std::floor(x);
            default: return false;
        }
    }
    void set_param(std::uint32_t id, float x) override { if (id < MAX_PARAMS) p[id] = x; }
    float get_param(std::uint32_t id) const override { return id < MAX_PARAMS ? p[id] : 0.0f; }
    bool meter(float* o) const override { m.read(o); return true; }
    void reset() override { for (auto& x : v) x = Voice{}; ms = MidiState{}; }
    void reposition(std::int64_t) override { for (auto& x : v) if (x.active) { x.held = false; x.amp.gate_off(p[DKPAS_P_SMP_R] * sr); } }
    void bounds(const Asset& a, double& s, double& e) const {
        s = std::min((double)p[DKPAS_P_SMP_START], (double)a.frames - 1);
        e = p[DKPAS_P_SMP_END] > 0 ? std::min((double)p[DKPAS_P_SMP_END], (double)a.frames) : (double)a.frames;
        if (e <= s) e = std::min((double)a.frames, s + 1);
    }
    void note_on(std::uint8_t note, std::uint8_t vel, std::uint8_t chn) {
        int z = -1;
        for (int k = 0; k < MAXZ; ++k)
            if (zones[k].a && note >= zones[k].lo && note <= zones[k].hi && vel >= zones[k].vlo && vel <= zones[k].vhi) { z = k; break; }
        if (z < 0) return;
        const int poly = (int)p[DKPAS_P_SMP_POLY];
        int slot = -1; std::uint64_t oldest = ~0ull;
        for (int i = 0; i < poly; ++i) if (!v[i].active) { slot = i; break; }
        if (slot < 0) for (int i = 0; i < poly; ++i) if (v[i].age < oldest) { oldest = v[i].age; slot = i; }
        Voice& x = v[slot];
        x = Voice{};
        const Asset& a = *zones[z].a;
        double s, e; bounds(a, s, e);
        x.active = true; x.held = true; x.note = note; x.chn = chn; x.zone = z; x.age = ++counter;
        const int root = zones[z].root;
        x.step = std::pow(2.0, (note - root + p[DKPAS_P_SMP_TUNE]) / 12.0) * (double)a.sample_rate / sr;
        x.pos = p[DKPAS_P_SMP_REVERSE] != 0 ? e - 1 : s;
        const double vs = p[DKPAS_P_SMP_VEL];
        x.vel = (1.0 - vs) + vs * (vel / 127.0);
        x.amp.gate_on();
    }
    void note_off(std::uint8_t note, std::uint8_t chn) {
        for (auto& x : v)
            if (x.active && x.held && x.note == note && x.chn == chn) {
                x.held = false;
                if (ms.sustain) x.sustained = true; else x.amp.gate_off(p[DKPAS_P_SMP_R] * sr);
            }
    }
    void event(const MidiEvent& e) {
        if (e.kind == MidiKind::NoteOn && e.data2 > 0) note_on(e.data1, e.data2, e.channel);
        else if (e.kind == MidiKind::NoteOff || e.kind == MidiKind::NoteOn) note_off(e.data1, e.channel);
        else if (e.kind == MidiKind::CC && e.data1 == 64) {
            ms.sustain = e.data2 >= 64;
            if (!ms.sustain) for (auto& x : v) if (x.active && x.sustained) { x.sustained = false; x.amp.gate_off(p[DKPAS_P_SMP_R] * sr); }
        } else if ((e.kind == MidiKind::CC && (e.data1 == 120 || e.data1 == 123)) || e.kind == MidiKind::AllNotesOff) {
            for (auto& x : v) if (x.active) { x.held = false; x.amp.gate_off(p[DKPAS_P_SMP_R] * sr); }
        } else if (e.kind == MidiKind::PitchBend) ms.bend_semi = 2.0 * (((int)e.data2 << 7 | e.data1) - 8192) / 8192.0;
    }
    void render(ProcessContext& c, std::uint32_t a, std::uint32_t b) {
        const double as = p[DKPAS_P_SMP_A] * sr, ds = p[DKPAS_P_SMP_D] * sr, sl = p[DKPAS_P_SMP_S];
        const bool loop = p[DKPAS_P_SMP_LOOP] != 0, rev = p[DKPAS_P_SMP_REVERSE] != 0;
        const int interp = (int)p[DKPAS_P_SMP_INTERP];
        const double fc = p[DKPAS_P_SMP_CUTOFF], q = p[DKPAS_P_SMP_RES], level = std::pow(10.0, p[DKPAS_P_SMP_LEVEL_DB] / 20.0);
        const bool filt = fc < 19999;
        const double bend = std::pow(2.0, ms.bend_semi / 12.0);
        for (auto& x : v) {
            if (!x.active) continue;
            const Asset& as_ = *zones[x.zone].a;
            double s, e; bounds(as_, s, e);
            double ls = std::clamp((double)p[DKPAS_P_SMP_LOOP_START], s, e - 1);
            double le = p[DKPAS_P_SMP_LOOP_END] > 0 ? std::clamp((double)p[DKPAS_P_SMP_LOOP_END], ls + 1, e) : e;
            for (std::uint32_t i = a; i < b; ++i) {
                const double env = x.amp.tick(as, ds, sl);
                if (x.amp.st == Env::OFF) { x.active = false; break; }
                if (!rev && loop && x.pos >= le) x.pos = ls + std::fmod(x.pos - ls, le - ls);
                if ((!rev && x.pos >= e) || (rev && x.pos < s)) { x.active = false; break; }
                const double g = env * x.vel * level;
                for (std::uint32_t ch = 0; ch < std::min(c.channels, 2u); ++ch) {
                    double y = interp == 0 ? sample_at(as_, ch, std::floor(x.pos), false)
                                           : sample_at(as_, ch, x.pos, interp == 2);
                    if (filt) y = x.f[ch].tick(y, fc, q, 0, sr);
                    c.out[ch][i] += (float)(y * g);
                }
                x.pos += rev ? -x.step * bend : x.step * bend;
            }
        }
    }
    void process(ProcessContext& c) override {
        std::uint32_t at = 0;
        for (std::uint32_t e = 0; e < c.n_events; ++e) {
            const std::uint32_t off = (std::uint32_t)std::clamp<std::int64_t>(c.events[e].sample, 0, c.n);
            if (off > at) { render(c, at, off); at = off; }
            event(c.events[e].ev);
        }
        if (at < c.n) render(c, at, c.n);
        m.update(c.out, c.channels, c.n);
    }
};

// ---------------- drum rack ----------------
struct DrumRackProc : Processor, SampleHost {
    static constexpr int PADS = 16, MAXV = 64;
    struct Voice { bool active = false; int pad = -1; double pos = 0, step = 1, vel = 1, fade = 1, fade_step = 0; };
    std::array<AssetRef, PADS> pad_sample{};
    std::array<Voice, MAXV> v{};
    std::array<float, MAX_PARAMS> p{};
    std::array<bool, MAX_PARAMS> known{};
    double sr = 48000.0;
    BlockMeter m;
    DrumRackProc() {
        for (int k = 0; k < PADS; ++k) {
            p[k * 4 + DKPAS_P_PAD_LEVEL] = 1; p[k * 4 + DKPAS_P_PAD_PAN] = 0; p[k * 4 + DKPAS_P_PAD_PITCH] = 0; p[k * 4 + DKPAS_P_PAD_CHOKE] = 0;
            for (int q = 0; q < 4; ++q) known[k * 4 + q] = true;
            p[DKPAS_P_PAD_OUT0 + k] = 0; known[DKPAS_P_PAD_OUT0 + k] = true;
        }
        p[DKPAS_P_DRUM_BASE_NOTE] = 36; known[DKPAS_P_DRUM_BASE_NOTE] = true;
        p[DKPAS_P_DRUM_LEVEL_DB] = -3; known[DKPAS_P_DRUM_LEVEL_DB] = true;
    }
    bool is_source() const override { return true; }
    bool wants_midi() const override { return true; }
    bool prepare(double s, std::uint32_t, std::uint32_t) override { sr = s; return true; }
    bool set_sample(std::uint32_t slot, AssetRef a, std::uint8_t, std::uint8_t, std::uint8_t, std::uint8_t, std::uint8_t) override {
        if (slot >= PADS || !a || a->frames == 0) return false;
        pad_sample[slot] = std::move(a);
        return true;
    }
    bool param_ok(std::uint32_t id, float x) const override {
        if (id >= MAX_PARAMS || !known[id] || !okf(x)) return false;
        if (id == DKPAS_P_DRUM_BASE_NOTE) return x >= 0 && x <= 112 && x == std::floor(x);
        if (id == DKPAS_P_DRUM_LEVEL_DB) return x >= -96 && x <= 12;
        if (id >= DKPAS_P_PAD_OUT0 && id < DKPAS_P_PAD_OUT0 + PADS) return x >= 0 && x <= MAX_AUX_OUT && x == std::floor(x);
        switch (id % 4) {
            case DKPAS_P_PAD_LEVEL: return x >= 0 && x <= 4;
            case DKPAS_P_PAD_PAN: return x >= -1 && x <= 1;
            case DKPAS_P_PAD_PITCH: return x >= -48 && x <= 48;
            default: return x >= 0 && x <= 8 && x == std::floor(x);
        }
    }
    void set_param(std::uint32_t id, float x) override { if (id < MAX_PARAMS) p[id] = x; }
    float get_param(std::uint32_t id) const override { return id < MAX_PARAMS ? p[id] : 0.0f; }
    bool meter(float* o) const override { m.read(o); return true; }
    void reset() override { for (auto& x : v) x = Voice{}; }
    void hit(int pad, std::uint8_t vel) {
        if (!pad_sample[pad]) return;
        const int choke = (int)p[pad * 4 + DKPAS_P_PAD_CHOKE];
        if (choke > 0)                                       // choke group: other pads of the group fade in 5 ms
            for (auto& x : v)
                if (x.active && x.pad != pad && (int)p[x.pad * 4 + DKPAS_P_PAD_CHOKE] == choke)
                    x.fade_step = 1.0 / (0.005 * sr);
        int slot = -1; double oldest = -1;
        for (int i = 0; i < MAXV; ++i) if (!v[i].active) { slot = i; break; }
        if (slot < 0) for (int i = 0; i < MAXV; ++i) if (v[i].pos > oldest) { oldest = v[i].pos; slot = i; }
        Voice& x = v[slot];
        x = Voice{};
        x.active = true; x.pad = pad; x.vel = vel / 127.0;
        x.step = std::pow(2.0, p[pad * 4 + DKPAS_P_PAD_PITCH] / 12.0) * (double)pad_sample[pad]->sample_rate / sr;
    }
    void render(ProcessContext& c, std::uint32_t a, std::uint32_t b) {
        for (auto& x : v) {
            if (!x.active) continue;
            const Asset& as = *pad_sample[x.pad];
            const double lvl = p[x.pad * 4 + DKPAS_P_PAD_LEVEL] * x.vel * std::pow(10.0, p[DKPAS_P_DRUM_LEVEL_DB] / 20.0);
            const double pan = p[x.pad * 4 + DKPAS_P_PAD_PAN];
            const double ang = (pan + 1.0) * 0.25 * std::numbers::pi;
            const double gl = pan == 0 ? 1.0 : std::cos(ang) * std::numbers::sqrt2, gr = pan == 0 ? 1.0 : std::sin(ang) * std::numbers::sqrt2;
            const int outi = (int)p[DKPAS_P_PAD_OUT0 + x.pad];
            float* const* dst = (outi > 0 && c.aux && (std::uint32_t)outi <= c.n_aux) ? c.aux[outi - 1] : c.out;
            for (std::uint32_t i = a; i < b; ++i) {
                if (x.pos >= (double)as.frames) { x.active = false; break; }
                if (x.fade_step > 0) { x.fade -= x.fade_step; if (x.fade <= 0) { x.active = false; break; } }
                const double g = lvl * x.fade;
                const double l = sample_at(as, 0, x.pos, true), r = as.channels > 1 ? sample_at(as, 1, x.pos, true) : l;
                dst[0][i] += (float)(l * g * gl);
                if (c.channels >= 2) dst[1][i] += (float)(r * g * gr);
                x.pos += x.step;
            }
        }
    }
    void process(ProcessContext& c) override {
        std::uint32_t at = 0;
        const int base = (int)p[DKPAS_P_DRUM_BASE_NOTE];
        for (std::uint32_t e = 0; e < c.n_events; ++e) {
            const std::uint32_t off = (std::uint32_t)std::clamp<std::int64_t>(c.events[e].sample, 0, c.n);
            if (off > at) { render(c, at, off); at = off; }
            const MidiEvent& ev = c.events[e].ev;
            if (ev.kind == MidiKind::NoteOn && ev.data2 > 0 && ev.data1 >= base && ev.data1 < base + PADS) hit(ev.data1 - base, ev.data2);
            else if ((ev.kind == MidiKind::CC && ev.data1 == 120) || ev.kind == MidiKind::AllNotesOff)
                for (auto& x : v) if (x.active) x.fade_step = 1.0 / (0.005 * sr);
        }
        if (at < c.n) render(c, at, c.n);
        m.update(c.out, c.channels, c.n);
    }
};

std::unique_ptr<Processor> make_instrument_processor(const char* type, double, std::uint32_t) {
    const std::string t = type;
    if (t == "synth") return std::make_unique<SynthProc>();
    if (t == "sampler") return std::make_unique<SamplerProc>();
    if (t == "drumrack") return std::make_unique<DrumRackProc>();
    return nullptr;
}

} // namespace dkpas
