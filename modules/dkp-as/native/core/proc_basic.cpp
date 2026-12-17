// core/proc_basic.cpp (DKP-DEV-011-R1, R1-ENG) — routing processors: track strip / send / gain, clip player,
// engine input, creative delay, latency node, metronome and the legacy oscillator and sine instrument.
#include "dkpas/graph.h"
#include "dkpas/params.h"
#include "dkpas/processors.h"
#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstring>
#include <numbers>

namespace dkpas {

static inline bool finite(float v) { return std::isfinite(v); }

// ---------------- meter helper (lock-free snapshot of the last block) ----------------
void BlockMeter::update(float* const* x, std::uint32_t ch, std::uint32_t n) {
    for (std::uint32_t c = 0; c < 2; ++c) {
        const float* s = x[std::min(c, ch - 1)];
        float pk = 0.0f;
        double sum = 0.0;
        for (std::uint32_t i = 0; i < n; ++i) {
            float a = std::fabs(s[i]);
            if (a > pk) pk = a;
            sum += (double)s[i] * s[i];
        }
        peak[c].store(pk, std::memory_order_relaxed);
        rms[c].store(n ? (float)std::sqrt(sum / n) : 0.0f, std::memory_order_relaxed);
        if (pk > 1.0f) clipped[c].store(true, std::memory_order_relaxed);
    }
}
void BlockMeter::read(float* out4) const {
    out4[0] = peak[0].load(std::memory_order_relaxed);
    out4[1] = peak[1].load(std::memory_order_relaxed);
    out4[2] = rms[0].load(std::memory_order_relaxed);
    out4[3] = rms[1].load(std::memory_order_relaxed);
}

// ---------------- strip / gain / send ----------------
// Constant-power pan; with pan_law off the centre is unity on both sides (internal gain stages, sends).
static inline void pan_gains(float pan, bool law, float& l, float& r) {
    if (pan == 0.0f && !law) { l = r = 1.0f; return; }
    double a = ((double)pan + 1.0) * 0.25 * std::numbers::pi;
    l = (float)std::cos(a);
    r = (float)std::sin(a);
}

struct StripProc : Processor {
    float gain = 1.0f, gain_t = 1.0f;     // current, target (live changes ramp over one block)
    float pan = 0.0f, pan_t = 0.0f;
    float mute = 0.0f, mute_t = 0.0f;     // 0 = open, 1 = muted
    float trim = 1.0f, trim_t = 1.0f;
    bool law = false, polarity = false, mono = false;
    float width = 1.0f;
    bool metered = false;
    BlockMeter m;
    std::uint32_t ch = 2;
    explicit StripProc(bool track_law, bool with_meter) : law(track_law), metered(with_meter) {}
    // initial values (set before prepare) apply immediately; later changes ramp over one block
    bool prepare(double, std::uint32_t, std::uint32_t c) override { ch = c; reset(); return true; }
    bool param_ok(std::uint32_t id, float v) const override {
        if (!finite(v)) return false;
        switch (id) {
            case DKPAS_P_GAIN: case DKPAS_P_TRIM: return v >= 0.0f && v <= 16.0f;
            case DKPAS_P_PAN: return v >= -1.0f && v <= 1.0f;
            case DKPAS_P_PAN_LAW: case DKPAS_P_MUTE: case DKPAS_P_POLARITY: case DKPAS_P_MONO: return v == 0.0f || v == 1.0f;
            case DKPAS_P_WIDTH: return v >= 0.0f && v <= 2.0f;
            default: return false;
        }
    }
    void set_param(std::uint32_t id, float v) override {
        switch (id) {
            case DKPAS_P_GAIN: gain_t = v; break;
            case DKPAS_P_PAN: pan_t = v; break;
            case DKPAS_P_PAN_LAW: law = v != 0.0f; break;
            case DKPAS_P_MUTE: mute_t = v; break;
            case DKPAS_P_POLARITY: polarity = v != 0.0f; break;
            case DKPAS_P_TRIM: trim_t = v; break;
            case DKPAS_P_MONO: mono = v != 0.0f; break;
            case DKPAS_P_WIDTH: width = v; break;
            default: break;
        }
    }
    float get_param(std::uint32_t id) const override {
        switch (id) {
            case DKPAS_P_GAIN: return gain_t;
            case DKPAS_P_PAN: return pan_t;
            case DKPAS_P_PAN_LAW: return law ? 1.0f : 0.0f;
            case DKPAS_P_MUTE: return mute_t;
            case DKPAS_P_POLARITY: return polarity ? 1.0f : 0.0f;
            case DKPAS_P_TRIM: return trim_t;
            case DKPAS_P_MONO: return mono ? 1.0f : 0.0f;
            case DKPAS_P_WIDTH: return width;
            default: return 0.0f;
        }
    }
    bool sample_accurate(std::uint32_t id) const override {
        return id == DKPAS_P_GAIN || id == DKPAS_P_PAN || id == DKPAS_P_MUTE;
    }
    bool meter(float* o) const override { if (!metered) return false; m.read(o); return true; }
    void reset() override { gain = gain_t; pan = pan_t; mute = mute_t; trim = trim_t; }
    void process(ProcessContext& c) override {
        const std::uint32_t n = c.n;
        if (!c.in) { if (metered) m.update(c.out, c.channels, n); return; }
        const float* ga = c.autom ? c.autom[DKPAS_P_GAIN] : nullptr;
        const float* pa = c.autom ? c.autom[DKPAS_P_PAN] : nullptr;
        const float* ma = c.autom ? c.autom[DKPAS_P_MUTE] : nullptr;
        const float pol = polarity ? -1.0f : 1.0f;
        const float inv = 1.0f / (float)n;
        const bool stereo = c.channels >= 2;
        if (!ga && !pa && !ma && gain == gain_t && pan == pan_t && mute == mute_t && trim == trim_t && !mono &&
            width == 1.0f) {                       // steady state: constant coefficients
            float pl, pr;
            pan_gains(pan, law, pl, pr);
            const float a = gain * (1.0f - mute) * trim * pol;
            const float kl = a * (stereo ? pl : 1.0f), kr = a * pr;
            for (std::uint32_t i = 0; i < n; ++i) c.out[0][i] = c.in[0][i] * kl;
            if (stereo) for (std::uint32_t i = 0; i < n; ++i) c.out[1][i] = c.in[1][i] * kr;
            for (std::uint32_t ch2 = 2; ch2 < c.channels; ++ch2)
                for (std::uint32_t i = 0; i < n; ++i) c.out[ch2][i] = c.in[ch2][i] * a;
            if (metered) m.update(c.out, c.channels, n);
            return;
        }
        for (std::uint32_t i = 0; i < n; ++i) {
            const float t = (float)(i + 1) * inv;   // live targets: linear ramp over the block
            float g = ga ? ga[i] : gain + (gain_t - gain) * t;
            float p = pa ? std::clamp(pa[i], -1.0f, 1.0f) : pan + (pan_t - pan) * t;
            float mu = ma ? (ma[i] >= 0.5f ? 1.0f : 0.0f) : mute + (mute_t - mute) * t;
            float tr = trim + (trim_t - trim) * t;
            float l = c.in[0][i] * tr * pol;
            float r = stereo ? c.in[1][i] * tr * pol : l;
            if (mono) { float s = 0.5f * (l + r); l = r = s; }
            if (width != 1.0f && stereo) {
                float mid = 0.5f * (l + r), side = 0.5f * (l - r) * width;
                l = mid + side; r = mid - side;
            }
            float pl, pr;
            pan_gains(p, law, pl, pr);
            const float a = g * (1.0f - mu);
            c.out[0][i] = l * a * (stereo ? pl : 1.0f);
            if (stereo) c.out[1][i] = r * a * pr;
        }
        for (std::uint32_t ch2 = 2; ch2 < c.channels; ++ch2)
            for (std::uint32_t i = 0; i < n; ++i) c.out[ch2][i] = c.in[ch2][i] * gain_t * (1.0f - mute_t) * pol;
        gain = gain_t; pan = pan_t; mute = mute_t; trim = trim_t;
        if (ga) { gain = gain_t = ga[n - 1]; }
        if (pa) { pan = pan_t = std::clamp(pa[n - 1], -1.0f, 1.0f); }
        if (ma) { mute = mute_t = ma[n - 1] >= 0.5f ? 1.0f : 0.0f; }
        if (metered) m.update(c.out, c.channels, n);
    }
};

// ---------------- engine input ----------------
struct InputProc : Processor {
    std::uint32_t first = 0, count = 2;
    BlockMeter m;
    bool is_source() const override { return true; }
    bool param_ok(std::uint32_t id, float v) const override {
        if (id == DKPAS_P_INPUT_FIRST) return v >= 0.0f && v < 64.0f && v == std::floor(v);
        if (id == DKPAS_P_INPUT_COUNT) return v == 0.0f || v == 1.0f || v == 2.0f;   // 0: all channels 1:1 (R1-F)
        return false;
    }
    void set_param(std::uint32_t id, float v) override {
        if (id == DKPAS_P_INPUT_FIRST) first = (std::uint32_t)v; else if (id == DKPAS_P_INPUT_COUNT) count = (std::uint32_t)v;
    }
    float get_param(std::uint32_t id) const override { return id == DKPAS_P_INPUT_FIRST ? (float)first : (float)count; }
    bool meter(float* o) const override { m.read(o); return true; }
    void process(ProcessContext& c) override {
        const float* ip = c.engine_in;
        const std::uint32_t ich = c.engine_in_ch;
        if (ip && ich > 0 && count == 0) {                  // every engine input channel to the same bus channel
            for (std::uint32_t k = 0; k < c.channels && k < ich; ++k)
                for (std::uint32_t i = 0; i < c.n; ++i) c.out[k][i] = ip[(std::size_t)i * ich + k];
        } else if (ip && ich > 0 && first < ich) {
            const std::uint32_t l = first, r = (count == 2 && first + 1 < ich) ? first + 1 : first;
            for (std::uint32_t i = 0; i < c.n; ++i) {
                c.out[0][i] = ip[(std::size_t)i * ich + l];
                if (c.channels >= 2) c.out[1][i] = ip[(std::size_t)i * ich + r];
            }
        }
        m.update(c.out, c.channels, c.n);
    }
};

// ---------------- creative delay (not compensated) / latency node (compensated) ----------------
struct DelayNodeProc : Processor {
    std::uint32_t d = 0;
    bool reports_latency = false;
    DelayLine line;
    DelayNodeProc(std::uint32_t samples, bool latency) : d(samples), reports_latency(latency) {}
    bool prepare(double, std::uint32_t, std::uint32_t ch) override { line.init(ch, d); return true; }
    void reset() override { line.clear(); }
    std::uint32_t latency() const override { return reports_latency ? d : 0; }
    std::uint32_t tail() const override { return d; }
    void process(ProcessContext& c) override {
        if (!c.in) return;
        for (std::uint32_t ch = 0; ch < c.channels; ++ch) std::memcpy(c.out[ch], c.in[ch], c.n * sizeof(float));
        line.process(c.out, c.n);
    }
};

// "fx.latency": the reported latency is a structural parameter (set before prepare)
struct LatencyProc : DelayNodeProc {
    LatencyProc() : DelayNodeProc(0, true) {}
    bool prepared_ = false;
    bool param_ok(std::uint32_t id, float v) const override {
        return id == DKPAS_P_LAT_SAMPLES && std::isfinite(v) && v >= 0 && v <= (float)MAX_LATENCY && v == std::floor(v);
    }
    bool structural(std::uint32_t id) const override { return id == DKPAS_P_LAT_SAMPLES; }
    void set_param(std::uint32_t id, float v) override { if (id == DKPAS_P_LAT_SAMPLES && !prepared_) d = (std::uint32_t)v; }
    float get_param(std::uint32_t) const override { return (float)d; }
    bool prepare(double sr, std::uint32_t mb, std::uint32_t ch) override { prepared_ = true; return DelayNodeProc::prepare(sr, mb, ch); }
};

// ---------------- clip player ----------------
struct ClipRegion {
    AssetRef asset;
    std::int64_t pos = 0;        // timeline sample of the first frame
    std::uint64_t src = 0;       // first asset frame
    std::uint64_t len = 0;       // frames
    float gain = 1.0f;
    float gl = 1.0f, gr = 1.0f;   // clip pan (constant power, unity at centre)
    std::uint64_t fade_in = 0, fade_out = 0;
    bool reverse = false;
};

struct ClipPlayerProc : Processor, ClipHost {
    std::vector<ClipRegion> regions;  // sorted by pos (prepare)
    std::uint64_t max_len = 0;
    bool is_source() const override { return true; }
    bool add_clip(AssetRef a, std::int64_t pos, std::uint64_t src, std::uint64_t len, float gain, float pan,
                  std::uint64_t fi, std::uint64_t fo, bool reverse) override {
        if (!a || pos < 0 || len == 0 || src >= a->frames || len > a->frames - src || !finite(gain) || gain < 0 ||
            gain > 16 || !finite(pan) || pan < -1 || pan > 1 || fi > len || fo > len)
            return false;
        ClipRegion r{std::move(a), pos, src, len, gain, 1.0f, 1.0f, fi, fo, reverse};
        pan_gains(pan, false, r.gl, r.gr);
        regions.push_back(std::move(r));
        return true;
    }
    bool prepare(double, std::uint32_t, std::uint32_t) override {
        std::stable_sort(regions.begin(), regions.end(), [](const ClipRegion& x, const ClipRegion& y) { return x.pos < y.pos; });
        max_len = 0;
        for (auto& r : regions) max_len = std::max(max_len, r.len);
        return true;
    }
    void process(ProcessContext& c) override {
        const std::int64_t p0 = c.pos, p1 = c.pos + c.n;
        const std::int64_t earliest = p0 - (std::int64_t)max_len;
        auto it = std::lower_bound(regions.begin(), regions.end(), earliest,
                                   [](const ClipRegion& r, std::int64_t v) { return r.pos < v; });
        for (; it != regions.end() && it->pos < p1; ++it) {
            const ClipRegion& r = *it;
            const std::int64_t rend = r.pos + (std::int64_t)r.len;
            if (rend <= p0) continue;
            const std::int64_t a = std::max(p0, r.pos), b = std::min(p1, rend);
            const Asset& as = *r.asset;
            const float* L = as.chan(0);
            const float* R = as.channels >= 2 ? as.chan(1) : L;
            for (std::int64_t t = a; t < b; ++t) {
                const std::uint64_t k = (std::uint64_t)(t - r.pos);
                const std::uint64_t s = r.reverse ? r.src + r.len - 1 - k : r.src + k;
                float g = r.gain;
                if (r.fade_in && k < r.fade_in) g *= (float)k / (float)r.fade_in;
                if (r.fade_out && r.len - k <= r.fade_out) g *= (float)(r.len - k) / (float)r.fade_out;
                const std::size_t i = (std::size_t)(t - p0);
                c.out[0][i] += L[s] * g * (c.channels >= 2 ? r.gl : 1.0f);
                if (c.channels >= 2) c.out[1][i] += R[s] * g * r.gr;
            }
        }
    }
};

// ---------------- Live launcher (R1-E) ----------------
// The audio of a track's session slots. The graph renders it from the block's segments (core/live.cpp) right after
// this (empty) process call, so the launcher has the same place in the graph as the arrangement clip player.
struct LauncherProc : Processor {
    bool is_source() const override { return true; }
    void process(ProcessContext&) override {}
};

// ---------------- metronome ----------------
struct MetronomeProc : Processor {
    float level = 0.5f;
    bool enabled = true;
    double sr = 48000.0;
    std::int64_t click_start = -1;   // sample of the current click
    bool accent = false;
    bool is_source() const override { return true; }
    bool prepare(double s, std::uint32_t, std::uint32_t) override { sr = s; return true; }
    void reset() override { click_start = -1; }
    // R1 (found by test_r1_graph): a loop wrap or seek moves time backwards; a click from the old timeline must
    // not continue (t - click_start < 0 made exp() overflow to infinity)
    void reposition(std::int64_t) override { click_start = -1; }
    bool param_ok(std::uint32_t id, float v) const override {
        if (id == DKPAS_P_MET_LEVEL) return finite(v) && v >= 0 && v <= 1;
        if (id == DKPAS_P_MET_ENABLED) return v == 0 || v == 1;
        return false;
    }
    void set_param(std::uint32_t id, float v) override { if (id == DKPAS_P_MET_LEVEL) level = v; else enabled = v != 0; }
    float get_param(std::uint32_t id) const override { return id == DKPAS_P_MET_LEVEL ? level : (enabled ? 1.0f : 0.0f); }
    void process(ProcessContext& c) override {
        if (!enabled || !c.playing || !c.graph) return;
        const TempoMap& tm = c.graph->tempo;
        const std::int64_t clen = (std::int64_t)(0.03 * sr);   // 30 ms click
        for (std::uint32_t i = 0; i < c.n; ++i) {
            const std::int64_t t = c.pos + i;
            const std::int64_t b = tm.next_boundary(t, 1.0);
            if (b == t) {
                click_start = t;
                const TempoSeg& s = tm.seg_at(t);
                double rel = tm.beat_at(t) - s.bar_beat;
                double bpb = tm.beats_per_bar(t);
                double inbar = std::fmod(rel, bpb);
                accent = std::fabs(inbar) < 1e-6 || std::fabs(inbar - bpb) < 1e-6;
            }
            if (click_start >= 0 && t >= click_start && t - click_start < clen) {
                const double k = (double)(t - click_start);
                const double f = accent ? 1600.0 : 1000.0;
                const float v = (float)(level * std::exp(-k / (0.006 * sr)) * std::sin(2.0 * std::numbers::pi * f * k / sr));
                for (std::uint32_t ch = 0; ch < c.channels; ++ch) c.out[ch][i] = v;
            }
        }
    }
};

// ---------------- legacy oscillator ----------------
struct OscProc : Processor {
    Oscillator osc;
    explicit OscProc(double f = 440.0, int wave = 0, double sr = 48000.0) { osc.set(f, sr, (WaveType)wave); }
    bool is_source() const override { return true; }
    void reset() override { osc.reset(); }
    void process(ProcessContext& c) override {
        osc.render(c.out[0], c.n);
        for (std::uint32_t ch = 1; ch < c.channels; ++ch) std::memcpy(c.out[ch], c.out[0], c.n * sizeof(float));
    }
};

// ---------------- legacy sine instrument (ADSR 5/50/0.7/200 ms), sample-accurate events ----------------
struct SineInstProc : Processor {
    struct V { bool active = false; std::uint8_t note = 0, chn = 0; double phase = 0, freq = 0, env = 0; float amp = 0;
               int stage = 0; };   // 1 A, 2 D, 3 S, 4 R
    std::array<V, 64> v{};
    double sr = 48000.0;
    bool is_source() const override { return true; }
    bool wants_midi() const override { return true; }
    bool prepare(double s, std::uint32_t, std::uint32_t) override { sr = s; return true; }
    void reset() override { for (auto& x : v) x = V{}; }
    void reposition(std::int64_t) override { for (auto& x : v) if (x.active) x.stage = 4; }
    void event(const MidiEvent& ev) {
        if (ev.kind == MidiKind::NoteOn && ev.data2 > 0) {
            std::size_t slot = v.size();
            for (std::size_t i = 0; i < v.size(); ++i) if (!v[i].active) { slot = i; break; }
            if (slot == v.size()) slot = 0;
            v[slot] = V{true, ev.data1, ev.channel, 0.0, midi_to_freq(ev.data1), 0.0, ev.data2 / 127.0f, 1};
        } else if (ev.kind == MidiKind::NoteOff || (ev.kind == MidiKind::NoteOn && ev.data2 == 0)) {
            for (auto& x : v)
                if (x.active && x.note == ev.data1 && x.chn == ev.channel && x.stage != 4) x.stage = 4;
        } else if (ev.kind == MidiKind::AllNotesOff || (ev.kind == MidiKind::CC && (ev.data1 == 123 || ev.data1 == 120))) {
            for (auto& x : v) if (x.active) x.stage = 4;
        }
    }
    void render(ProcessContext& c, std::uint32_t a, std::uint32_t b) {
        const double aS = 0.005 * sr, dS = 0.05 * sr, sL = 0.7, rS = 0.2 * sr;
        for (auto& x : v) {
            if (!x.active) continue;
            for (std::uint32_t i = a; i < b; ++i) {
                if (x.stage == 1) { x.env += 1.0 / aS; if (x.env >= 1.0) { x.env = 1.0; x.stage = 2; } }
                else if (x.stage == 2) { x.env -= (1.0 - sL) / dS; if (x.env <= sL) { x.env = sL; x.stage = 3; } }
                else if (x.stage == 3) { x.env = sL; }
                else if (x.stage == 4) { x.env -= 1.0 / rS; if (x.env <= 0.0) { x.env = 0.0; x.active = false; break; } }
                const float s = (float)(x.amp * x.env * std::sin(x.phase));
                for (std::uint32_t ch = 0; ch < c.channels; ++ch) c.out[ch][i] += s;
                x.phase += 2.0 * std::numbers::pi * x.freq / sr;
                if (x.phase > 2.0 * std::numbers::pi) x.phase -= 2.0 * std::numbers::pi;
            }
        }
    }
    void process(ProcessContext& c) override {
        std::uint32_t at = 0;
        for (std::uint32_t e = 0; e < c.n_events; ++e) {
            std::uint32_t off = (std::uint32_t)std::clamp<std::int64_t>(c.events[e].sample, 0, c.n);
            if (off > at) { render(c, at, off); at = off; }
            event(c.events[e].ev);
        }
        if (at < c.n) render(c, at, c.n);
    }
};

std::unique_ptr<Processor> make_basic_processor(const char* type, double sr, std::uint32_t channels) {
    const std::string t = type;
    if (t == "strip") return std::make_unique<StripProc>(true, true);
    if (t == "gain") return std::make_unique<StripProc>(false, true);
    if (t == "send") return std::make_unique<StripProc>(false, false);
    if (t == "fx.utility") return std::make_unique<StripProc>(false, true);
    if (t == "input") return std::make_unique<InputProc>();
    if (t == "clips") return std::make_unique<ClipPlayerProc>();
    if (t == "launcher") return std::make_unique<LauncherProc>();
    if (t == "metronome") return std::make_unique<MetronomeProc>();
    if (t == "fx.latency") return std::make_unique<LatencyProc>();
    if (t == "osc") return std::make_unique<OscProc>(440.0, 0, sr);
    if (t == "sine_inst") return std::make_unique<SineInstProc>();
    return nullptr;
}

std::unique_ptr<Processor> make_delay_node(std::uint32_t samples, bool reports_latency) {
    return std::make_unique<DelayNodeProc>(samples, reports_latency);
}
std::unique_ptr<Processor> make_osc(double freq, int wave, double sr) { return std::make_unique<OscProc>(freq, wave, sr); }

std::unique_ptr<Processor> make_processor(const char* type, double sr, std::uint32_t channels) {
    if (!type) return nullptr;
    if (auto p = make_basic_processor(type, sr, channels)) return p;
    if (auto p = make_fx_processor(type, sr, channels)) return p;
    if (auto p = make_instrument_processor(type, sr, channels)) return p;
    if (std::string(type) == "plugin") return make_plugin_processor();
    return nullptr;
}

} // namespace dkpas
