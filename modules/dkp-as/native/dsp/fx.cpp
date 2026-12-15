// dsp/fx.cpp (DKP-DEV-011-R1, R1-FX) — native effects FX-02…FX-11 and the true-peak limiter.
// Algorithms: RBJ Audio EQ Cookbook biquads (EQ), log-domain feed-forward compressor with soft knee
// (Giannoulis/Massberg/Reiss 2012), look-ahead limiter with min-filter + box smoothing (guaranteed sample-peak
// ceiling), ITU-R BS.1770-4 Annex 2 4x interpolator for true peak, Schroeder/Moorer reverb (comb + allpass),
// Zavalishin TPT state-variable filter, modulated fractional delay (chorus/flanger). All memory is allocated in
// prepare(); process() is allocation-free.
#include "dkpas/graph.h"
#include "dkpas/params.h"
#include "dkpas/processors.h"
#include "dkpas/truepeak.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <numbers>
#include <string>
#include <vector>

namespace dkpas {

static constexpr double PI = std::numbers::pi;
static inline bool fin(float v) { return std::isfinite(v); }
static inline double db2lin(double db) { return std::pow(10.0, db / 20.0); }
static inline double lin2db(double x) { return 20.0 * std::log10(std::max(x, 1e-30)); }
static inline float sanitize(float x) { return std::isfinite(x) ? x : 0.0f; }

// ---------------- biquad (TDF-II, double state) ----------------
struct Biquad {
    double b0 = 1, b1 = 0, b2 = 0, a1 = 0, a2 = 0;
    double z1[MAX_CHANNELS] = {}, z2[MAX_CHANNELS] = {};
    void reset() { std::fill(z1, z1 + MAX_CHANNELS, 0.0); std::fill(z2, z2 + MAX_CHANNELS, 0.0); }
    inline float tick(std::uint32_t c, float xf) {
        double x = xf;
        double y = b0 * x + z1[c];
        z1[c] = b1 * x - a1 * y + z2[c];
        z2[c] = b2 * x - a2 * y;
        return (float)y;
    }
    // RBJ cookbook. kind: 0 bell, 1 low shelf, 2 high shelf, 3 off, 4 HP, 5 LP, 6 BP (const 0 dB peak), 7 notch
    void design(int kind, double f, double q, double gain_db, double sr) {
        f = std::clamp(f, 10.0, 0.49 * sr);
        q = std::clamp(q, 0.05, 40.0);
        const double A = std::pow(10.0, gain_db / 40.0);
        const double w0 = 2.0 * PI * f / sr, cw = std::cos(w0), sw = std::sin(w0);
        const double alpha = sw / (2.0 * q);
        double B0, B1, B2, A0, A1, A2;
        switch (kind) {
            case 0: B0 = 1 + alpha * A; B1 = -2 * cw; B2 = 1 - alpha * A; A0 = 1 + alpha / A; A1 = -2 * cw; A2 = 1 - alpha / A; break;
            case 1: {
                const double s = 2 * std::sqrt(A) * alpha;
                B0 = A * ((A + 1) - (A - 1) * cw + s); B1 = 2 * A * ((A - 1) - (A + 1) * cw); B2 = A * ((A + 1) - (A - 1) * cw - s);
                A0 = (A + 1) + (A - 1) * cw + s; A1 = -2 * ((A - 1) + (A + 1) * cw); A2 = (A + 1) + (A - 1) * cw - s; break;
            }
            case 2: {
                const double s = 2 * std::sqrt(A) * alpha;
                B0 = A * ((A + 1) + (A - 1) * cw + s); B1 = -2 * A * ((A - 1) + (A + 1) * cw); B2 = A * ((A + 1) + (A - 1) * cw - s);
                A0 = (A + 1) - (A - 1) * cw + s; A1 = 2 * ((A - 1) - (A + 1) * cw); A2 = (A + 1) - (A - 1) * cw - s; break;
            }
            case 4: B0 = (1 + cw) / 2; B1 = -(1 + cw); B2 = (1 + cw) / 2; A0 = 1 + alpha; A1 = -2 * cw; A2 = 1 - alpha; break;
            case 5: B0 = (1 - cw) / 2; B1 = 1 - cw; B2 = (1 - cw) / 2; A0 = 1 + alpha; A1 = -2 * cw; A2 = 1 - alpha; break;
            case 6: B0 = alpha; B1 = 0; B2 = -alpha; A0 = 1 + alpha; A1 = -2 * cw; A2 = 1 - alpha; break;
            case 7: B0 = 1; B1 = -2 * cw; B2 = 1; A0 = 1 + alpha; A1 = -2 * cw; A2 = 1 - alpha; break;
            default: b0 = 1; b1 = b2 = a1 = a2 = 0; return;
        }
        b0 = B0 / A0; b1 = B1 / A0; b2 = B2 / A0; a1 = A1 / A0; a2 = A2 / A0;
    }
};

// Parameter storage common to the effects: values validated by param_ok, applied in process.
struct ParamSet {
    std::array<float, MAX_PARAMS> v{};
    std::array<bool, MAX_PARAMS> known{};
};

struct FxBase : Processor {
    ParamSet ps;
    double sr = 48000.0;
    std::uint32_t ch = 2;
    BlockMeter meter_out;
    bool dirty = true;
    bool prepared = false;
    void def(std::uint32_t id, float value) { ps.v[id] = value; ps.known[id] = true; }
    virtual bool range(std::uint32_t id, float v) const = 0;
    bool param_ok(std::uint32_t id, float v) const override { return id < MAX_PARAMS && ps.known[id] && fin(v) && range(id, v); }
    // structural parameters (latency, oversampling) are fixed once the graph is prepared
    void set_param(std::uint32_t id, float v) override {
        if (id < MAX_PARAMS && !(prepared && structural(id))) { ps.v[id] = v; dirty = true; }
    }
    float get_param(std::uint32_t id) const override { return id < MAX_PARAMS ? ps.v[id] : 0.0f; }
    bool prepare(double s, std::uint32_t, std::uint32_t c) override {
        sr = s; ch = c; dirty = true;
        const bool ok = alloc();
        prepared = true;
        return ok;
    }
    virtual bool alloc() { return true; }
    bool meter(float* o) const override { meter_out.read(o); return true; }
    // automated parameters are applied every 32 samples (documented block accuracy for effect parameters)
    template <class F>
    void run(ProcessContext& c, F&& body) {
        // sub-blocks on an absolute 32-sample grid: the result does not depend on the device block size, so
        // playback and offline export are identical
        constexpr std::uint32_t SUB = 32;
        for (std::uint32_t a = 0; a < c.n;) {
            const std::uint32_t to_grid = SUB - (std::uint32_t)(((c.pos + a) % SUB + SUB) % SUB);
            const std::uint32_t b = std::min(c.n, a + to_grid);
            if (c.autom) {
                for (std::uint32_t id = 0; id < MAX_PARAMS; ++id)
                    if (c.autom[id] && ps.known[id]) {
                        float val = c.autom[id][a];
                        if (fin(val) && range(id, val) && val != ps.v[id]) { ps.v[id] = val; dirty = true; }
                    }
            }
            body(a, b);
            a = b;
        }
        for (std::uint32_t k = 0; k < c.channels; ++k)
            for (std::uint32_t i = 0; i < c.n; ++i) c.out[k][i] = sanitize(c.out[k][i]);
        meter_out.update(c.out, c.channels, c.n);
    }
};

// ---------------- FX-02 parametric EQ ----------------
struct EqProc : FxBase {
    Biquad hp, lp, band[4];
    EqProc() {
        def(DKPAS_P_EQ_HP_ON, 0); def(DKPAS_P_EQ_HP_FREQ, 30); def(DKPAS_P_EQ_LP_ON, 0); def(DKPAS_P_EQ_LP_FREQ, 18000);
        def(DKPAS_P_EQ_OUT, 0); def(DKPAS_P_EQ_HP_Q, 0.7071f); def(DKPAS_P_EQ_LP_Q, 0.7071f);
        const float f[4] = {100, 500, 2000, 8000};
        for (int k = 0; k < 4; ++k) {
            def(DKPAS_P_EQ_BAND0 + k * 4 + 0, 0); def(DKPAS_P_EQ_BAND0 + k * 4 + 1, f[k]);
            def(DKPAS_P_EQ_BAND0 + k * 4 + 2, 0); def(DKPAS_P_EQ_BAND0 + k * 4 + 3, 0.7071f);
        }
    }
    bool range(std::uint32_t id, float v) const override {
        if (id == DKPAS_P_EQ_HP_ON || id == DKPAS_P_EQ_LP_ON) return v == 0 || v == 1;
        if (id == DKPAS_P_EQ_HP_FREQ || id == DKPAS_P_EQ_LP_FREQ) return v >= 10 && v <= 24000;
        if (id == DKPAS_P_EQ_OUT) return v >= -48 && v <= 24;
        if (id == DKPAS_P_EQ_HP_Q || id == DKPAS_P_EQ_LP_Q) return v >= 0.1f && v <= 20;
        std::uint32_t k = (id - DKPAS_P_EQ_BAND0) % 4;
        if (k == 0) return v == 0 || v == 1 || v == 2 || v == 3;
        if (k == 1) return v >= 10 && v <= 24000;
        if (k == 2) return v >= -30 && v <= 30;
        return v >= 0.05f && v <= 40;
    }
    void reset() override { hp.reset(); lp.reset(); for (auto& b : band) b.reset(); }
    void design() {
        hp.design(ps.v[DKPAS_P_EQ_HP_ON] ? 4 : 3, ps.v[DKPAS_P_EQ_HP_FREQ], ps.v[DKPAS_P_EQ_HP_Q], 0, sr);
        lp.design(ps.v[DKPAS_P_EQ_LP_ON] ? 5 : 3, ps.v[DKPAS_P_EQ_LP_FREQ], ps.v[DKPAS_P_EQ_LP_Q], 0, sr);
        for (int k = 0; k < 4; ++k) {
            const std::uint32_t b = DKPAS_P_EQ_BAND0 + k * 4;
            band[k].design((int)ps.v[b], ps.v[b + 1], ps.v[b + 3], ps.v[b + 2], sr);
        }
        dirty = false;
    }
    void process(ProcessContext& c) override {
        if (!c.in) return;
        run(c, [&](std::uint32_t a, std::uint32_t b) {
            if (dirty) design();
            const float og = (float)db2lin(ps.v[DKPAS_P_EQ_OUT]);
            const bool hpon = ps.v[DKPAS_P_EQ_HP_ON] != 0, lpon = ps.v[DKPAS_P_EQ_LP_ON] != 0;
            for (std::uint32_t k = 0; k < c.channels; ++k)
                for (std::uint32_t i = a; i < b; ++i) {
                    float x = c.in[k][i];
                    if (hpon) x = hp.tick(k, x);
                    for (int q = 0; q < 4; ++q)
                        if (ps.v[DKPAS_P_EQ_BAND0 + q * 4] != 3) x = band[q].tick(k, x);
                    if (lpon) x = lp.tick(k, x);
                    c.out[k][i] = x * og;
                }
        });
    }
};

// ---------------- dynamics (FX-03 compressor, FX-05 gate/expander) ----------------
struct CompProc : FxBase {
    double env_db = 0.0;     // smoothed gain reduction (dB, <= 0)
    BlockMeter gr;           // gain reduction meter
    CompProc() {
        def(DKPAS_P_DYN_THRESHOLD, -18); def(DKPAS_P_DYN_RATIO, 4); def(DKPAS_P_DYN_ATTACK, 10); def(DKPAS_P_DYN_RELEASE, 100);
        def(DKPAS_P_DYN_MAKEUP, 0); def(DKPAS_P_DYN_KNEE, 0); def(DKPAS_P_DYN_SIDECHAIN, 0); def(DKPAS_P_DYN_MIX, 1);
    }
    bool range(std::uint32_t id, float v) const override {
        switch (id) {
            case DKPAS_P_DYN_THRESHOLD: return v >= -80 && v <= 0;
            case DKPAS_P_DYN_RATIO: return v >= 1 && v <= 100;
            case DKPAS_P_DYN_ATTACK: return v >= 0.01f && v <= 500;
            case DKPAS_P_DYN_RELEASE: return v >= 1 && v <= 5000;
            case DKPAS_P_DYN_MAKEUP: return v >= -24 && v <= 48;
            case DKPAS_P_DYN_KNEE: return v >= 0 && v <= 24;
            case DKPAS_P_DYN_SIDECHAIN: return v == 0 || v == 1;
            case DKPAS_P_DYN_MIX: return v >= 0 && v <= 1;
            default: return false;
        }
    }
    void reset() override { env_db = 0.0; }
    // static curve (dB in -> dB gain), soft knee of width W
    static double curve(double x, double T, double R, double W) {
        if (W > 0 && 2 * (x - T) > -W && 2 * (x - T) < W) {
            const double d = x - T + W / 2;
            return (1.0 / R - 1.0) * d * d / (2.0 * W);
        }
        if (2 * (x - T) >= W) return (T + (x - T) / R) - x;
        return 0.0;
    }
    void process(ProcessContext& c) override {
        if (!c.in) return;
        run(c, [&](std::uint32_t a, std::uint32_t b) {
            const double T = ps.v[DKPAS_P_DYN_THRESHOLD], R = ps.v[DKPAS_P_DYN_RATIO], W = ps.v[DKPAS_P_DYN_KNEE];
            const double ka = std::exp(-1.0 / (0.001 * ps.v[DKPAS_P_DYN_ATTACK] * sr));
            const double kr = std::exp(-1.0 / (0.001 * ps.v[DKPAS_P_DYN_RELEASE] * sr));
            const double mk = db2lin(ps.v[DKPAS_P_DYN_MAKEUP]);
            const float mix = ps.v[DKPAS_P_DYN_MIX];
            const bool sc = ps.v[DKPAS_P_DYN_SIDECHAIN] != 0 && c.sc;
            const float* const* det = sc ? c.sc : c.in;
            for (std::uint32_t i = a; i < b; ++i) {
                double pk = 0.0;
                for (std::uint32_t k = 0; k < c.channels; ++k) pk = std::max(pk, (double)std::fabs(det[k][i]));
                const double g = curve(lin2db(pk), T, R, W);           // target gain (dB, <= 0)
                env_db = g < env_db ? ka * env_db + (1 - ka) * g : kr * env_db + (1 - kr) * g;
                const float gain = (float)(db2lin(env_db) * mk);
                for (std::uint32_t k = 0; k < c.channels; ++k)
                    c.out[k][i] = c.in[k][i] * (mix * gain + (1.0f - mix));
            }
        });
        float g4[4] = {(float)-env_db, (float)-env_db, 0, 0};
        float* p[2] = {&g4[0], &g4[1]};
        gr.update(p, 2, 1);
    }
};

struct GateProc : FxBase {
    double env = 1.0;        // smoothed linear gain
    bool open = false;
    std::int64_t hold_left = 0;
    GateProc() {
        def(DKPAS_P_DYN_THRESHOLD, -40); def(DKPAS_P_DYN_RATIO, 100); def(DKPAS_P_DYN_ATTACK, 0.5f); def(DKPAS_P_DYN_RELEASE, 100);
        def(DKPAS_P_DYN_HOLD, 20); def(DKPAS_P_DYN_RANGE, -80); def(DKPAS_P_DYN_HYST, 4); def(DKPAS_P_DYN_SIDECHAIN, 0);
    }
    bool range(std::uint32_t id, float v) const override {
        switch (id) {
            case DKPAS_P_DYN_THRESHOLD: return v >= -100 && v <= 0;
            case DKPAS_P_DYN_RATIO: return v >= 1 && v <= 100;
            case DKPAS_P_DYN_ATTACK: return v >= 0.01f && v <= 500;
            case DKPAS_P_DYN_RELEASE: return v >= 1 && v <= 5000;
            case DKPAS_P_DYN_HOLD: return v >= 0 && v <= 2000;
            case DKPAS_P_DYN_RANGE: return v >= -120 && v <= 0;
            case DKPAS_P_DYN_HYST: return v >= 0 && v <= 24;
            case DKPAS_P_DYN_SIDECHAIN: return v == 0 || v == 1;
            default: return false;
        }
    }
    void reset() override { env = 1.0; open = false; hold_left = 0; }
    void process(ProcessContext& c) override {
        if (!c.in) return;
        run(c, [&](std::uint32_t a, std::uint32_t b) {
            const double T = ps.v[DKPAS_P_DYN_THRESHOLD], H = ps.v[DKPAS_P_DYN_HYST], R = ps.v[DKPAS_P_DYN_RATIO];
            const double floor_lin = db2lin(ps.v[DKPAS_P_DYN_RANGE]);
            const double ka = std::exp(-1.0 / (0.001 * ps.v[DKPAS_P_DYN_ATTACK] * sr));
            const double kr = std::exp(-1.0 / (0.001 * ps.v[DKPAS_P_DYN_RELEASE] * sr));
            const std::int64_t hold = (std::int64_t)(0.001 * ps.v[DKPAS_P_DYN_HOLD] * sr);
            const bool sc = ps.v[DKPAS_P_DYN_SIDECHAIN] != 0 && c.sc;
            const float* const* det = sc ? c.sc : c.in;
            for (std::uint32_t i = a; i < b; ++i) {
                double pk = 0.0;
                for (std::uint32_t k = 0; k < c.channels; ++k) pk = std::max(pk, (double)std::fabs(det[k][i]));
                const double x = lin2db(pk);
                if (x >= T) { open = true; hold_left = hold; }
                else if (open && x < T - H) { if (hold_left > 0) --hold_left; else open = false; }
                double target;
                if (open) target = 1.0;
                else if (R >= 100) target = floor_lin;                       // gate
                else target = std::max(floor_lin, db2lin((x - T) * (R - 1.0)));  // downward expander
                env = target > env ? ka * env + (1 - ka) * target : kr * env + (1 - kr) * target;
                for (std::uint32_t k = 0; k < c.channels; ++k) c.out[k][i] = (float)(c.in[k][i] * env);
            }
        });
    }
};

// ---------------- FX-04 look-ahead limiter (sample peak or true peak) ----------------
struct LimiterProc : FxBase {
    // Look-ahead limiter. Detection d[n] = |x[n]| (sample peak) or the 4x interpolated peak around x[n-8] (true
    // peak). Required gain r[n] = min(1, ceiling / d[n]); sliding minimum over L+1 samples; instant attack,
    // exponential release; box average over L+1 samples. Every gain averaged at the output of a sample is <= the
    // gain that sample requires, so the ceiling holds exactly for sample peak (true peak: within the
    // interpolation accuracy). Latency = L (+8 in true-peak mode); look-ahead and mode are fixed after prepare.
    std::uint32_t L = 0, D = 0;           // look-ahead, extra detector delay
    DelayLine audio;
    std::vector<float> box;               // L+1
    double box_sum = 0.0;
    std::uint32_t bp = 0;
    double rel = 1.0;
    std::vector<std::uint64_t> dq;        // monotonic deque (sliding minimum), capacity L+2
    std::vector<float> dqv;
    std::uint32_t dq_head = 0, dq_size = 0;
    std::uint64_t idx = 0;
    TruePeakDetector tp[MAX_CHANNELS];
    std::array<float, MAX_BLOCK> gains{};
    float last_gr_db = 0.0f;
    LimiterProc() {
        def(DKPAS_P_LIM_CEILING, -1.0f); def(DKPAS_P_LIM_RELEASE, 50); def(DKPAS_P_LIM_LOOKAHEAD, 5);
        def(DKPAS_P_LIM_TRUE_PEAK, 1); def(DKPAS_P_LIM_INPUT, 0);
    }
    bool structural(std::uint32_t id) const override { return id == DKPAS_P_LIM_LOOKAHEAD || id == DKPAS_P_LIM_TRUE_PEAK; }
    bool range(std::uint32_t id, float v) const override {
        switch (id) {
            case DKPAS_P_LIM_CEILING: return v >= -30 && v <= 0;
            case DKPAS_P_LIM_RELEASE: return v >= 1 && v <= 2000;
            case DKPAS_P_LIM_LOOKAHEAD: return v >= 0.5f && v <= 20;
            case DKPAS_P_LIM_TRUE_PEAK: return v == 0 || v == 1;
            case DKPAS_P_LIM_INPUT: return v >= -24 && v <= 36;
            default: return false;
        }
    }
    bool alloc() override {
        (void)Fir4x::get();
        L = std::max<std::uint32_t>(1, (std::uint32_t)std::lround(0.001 * ps.v[DKPAS_P_LIM_LOOKAHEAD] * sr));
        D = ps.v[DKPAS_P_LIM_TRUE_PEAK] != 0 ? (std::uint32_t)Fir4x::DELAY : 0;
        audio.init(ch, L + D);
        box.assign(L + 1, 1.0f);
        dq.assign(L + 2, 0);
        dqv.assign(L + 2, 1.0f);
        reset();
        return true;
    }
    std::uint32_t latency() const override { return L + D; }
    std::uint32_t tail() const override { return L + D; }
    void reset() override {
        audio.clear();
        std::fill(box.begin(), box.end(), 1.0f);
        box_sum = (double)(L + 1);
        bp = 0; rel = 1.0; dq_head = dq_size = 0; idx = 0;
        for (auto& t : tp) t.reset();
    }
    bool meter(float* o) const override { meter_out.read(o); o[2] = last_gr_db; o[3] = last_gr_db; return true; }
    void process(ProcessContext& c) override {
        if (!c.in) return;
        const std::uint32_t cap = L + 2;
        const bool tpon = D > 0;
        run(c, [&](std::uint32_t a, std::uint32_t b) {
            const double ceil_lin = db2lin(ps.v[DKPAS_P_LIM_CEILING]);
            const float ig = (float)db2lin(ps.v[DKPAS_P_LIM_INPUT]);
            const double kr = std::exp(-1.0 / (0.001 * ps.v[DKPAS_P_LIM_RELEASE] * sr));
            for (std::uint32_t i = a; i < b; ++i) {
                double pk = 0.0;
                for (std::uint32_t k = 0; k < c.channels; ++k) {
                    const float x = c.in[k][i] * ig;
                    c.out[k][i] = x;
                    pk = std::max(pk, tpon ? (double)tp[k].push(x) : std::fabs((double)x));
                }
                const float g_req = pk > ceil_lin ? (float)(ceil_lin / pk) : 1.0f;
                while (dq_size > 0 && dqv[(dq_head + dq_size - 1) % cap] >= g_req) --dq_size;
                dq[(dq_head + dq_size) % cap] = idx;
                dqv[(dq_head + dq_size) % cap] = g_req;
                ++dq_size;
                while (dq_size > 0 && idx - dq[dq_head] > L) { dq_head = (dq_head + 1) % cap; --dq_size; }
                const double gmin = dqv[dq_head];
                rel = gmin < rel ? gmin : std::min(gmin, kr * rel + (1 - kr) * gmin);
                box_sum += rel - box[bp];
                box[bp] = (float)rel;
                bp = (bp + 1) % (L + 1);
                gains[i] = (float)std::min(1.0, box_sum / (double)(L + 1));
                ++idx;
            }
        });
        audio.process(c.out, c.n);
        float mg = 1.0f;
        for (std::uint32_t i = 0; i < c.n; ++i) {
            mg = std::min(mg, gains[i]);
            for (std::uint32_t k = 0; k < c.channels; ++k) c.out[k][i] *= gains[i];
        }
        last_gr_db = (float)-lin2db(mg);
        meter_out.update(c.out, c.channels, c.n);
    }
};

// ---------------- FX-06 delay ----------------
struct DelayFxProc : FxBase {
    std::vector<float> buf;               // ch * size
    std::uint32_t size = 0, wp = 0;
    double damp_z[MAX_CHANNELS] = {};
    double cur_d = -1.0;                  // smoothed delay (samples)
    DelayFxProc() {
        def(DKPAS_P_DLY_TIME_MS, 250); def(DKPAS_P_DLY_FEEDBACK, 0.3f); def(DKPAS_P_DLY_MIX, 0.3f); def(DKPAS_P_DLY_SYNC, 0);
        def(DKPAS_P_DLY_BEATS, 0.5f); def(DKPAS_P_DLY_PINGPONG, 0); def(DKPAS_P_DLY_DAMP_HZ, 20000);
    }
    bool range(std::uint32_t id, float v) const override {
        switch (id) {
            case DKPAS_P_DLY_TIME_MS: return v >= 0 && v <= 4000;
            case DKPAS_P_DLY_FEEDBACK: return v >= 0 && v <= 0.98f;
            case DKPAS_P_DLY_MIX: return v >= 0 && v <= 1;
            case DKPAS_P_DLY_SYNC: case DKPAS_P_DLY_PINGPONG: return v == 0 || v == 1;
            case DKPAS_P_DLY_BEATS: return v >= 1.0f / 64 && v <= 8;
            case DKPAS_P_DLY_DAMP_HZ: return v >= 200 && v <= 24000;
            default: return false;
        }
    }
    bool alloc() override { size = (std::uint32_t)(4.5 * sr) + 4; buf.assign((std::size_t)ch * size, 0.0f); reset(); return true; }
    void reset() override { std::fill(buf.begin(), buf.end(), 0.0f); wp = 0; std::fill(damp_z, damp_z + MAX_CHANNELS, 0.0); cur_d = -1; }
    std::uint32_t tail() const override {
        double d = 0.001 * ps.v[DKPAS_P_DLY_TIME_MS] * sr;
        double fb = ps.v[DKPAS_P_DLY_FEEDBACK];
        double reps = fb > 0 ? std::log(1e-4) / std::log(fb) : 1.0;
        return (std::uint32_t)std::min(60.0 * sr, d * (reps + 1));
    }
    void process(ProcessContext& c) override {
        if (!c.in) return;
        run(c, [&](std::uint32_t a, std::uint32_t b) {
            double target;
            if (ps.v[DKPAS_P_DLY_SYNC] != 0 && c.graph) {
                const TempoSeg& s = c.graph->tempo.seg_at(c.pos + a);
                target = ps.v[DKPAS_P_DLY_BEATS] * 60.0 / s.bpm * sr;
            } else {
                target = 0.001 * ps.v[DKPAS_P_DLY_TIME_MS] * sr;
            }
            target = std::clamp(target, 1.0, (double)size - 3.0);
            if (cur_d < 0) cur_d = target;
            const double fb = ps.v[DKPAS_P_DLY_FEEDBACK], mix = ps.v[DKPAS_P_DLY_MIX];
            // damping of the feedback path; at 20 kHz and above it is off (an exact echo)
            const double dc = ps.v[DKPAS_P_DLY_DAMP_HZ] >= 20000 ? 0.0 : std::exp(-2.0 * PI * ps.v[DKPAS_P_DLY_DAMP_HZ] / sr);
            const bool pp = ps.v[DKPAS_P_DLY_PINGPONG] != 0 && c.channels >= 2;
            for (std::uint32_t i = a; i < b; ++i) {
                cur_d += (target - cur_d) * 0.001;                 // smooth time changes
                if (std::fabs(cur_d - target) < 1e-6) cur_d = target;
                const double rpos = (double)wp - cur_d;
                const double rp = rpos < 0 ? rpos + size : rpos;
                const std::uint32_t i0 = (std::uint32_t)rp;
                const double fr = rp - i0;
                const std::uint32_t i1 = (i0 + 1) % size;
                float wet[MAX_CHANNELS];
                for (std::uint32_t k = 0; k < c.channels; ++k) {
                    const float* bk = buf.data() + (std::size_t)k * size;
                    wet[k] = (float)(bk[i0] * (1.0 - fr) + bk[i1] * fr);
                }
                for (std::uint32_t k = 0; k < c.channels; ++k) {
                    const float fbsrc = pp ? wet[k ^ 1u] : wet[k];
                    damp_z[k] = (1 - dc) * fbsrc + dc * damp_z[k];
                    float* bk = buf.data() + (std::size_t)k * size;
                    const float inx = pp ? (k == 0 ? 0.5f * (c.in[0][i] + c.in[1][i]) : 0.0f) : c.in[k][i];
                    bk[wp] = (float)(inx + fb * damp_z[k]);
                    c.out[k][i] = (float)(c.in[k][i] * (1.0 - mix) + wet[k] * mix);
                }
                wp = (wp + 1) % size;
            }
        });
    }
};

// ---------------- FX-07 algorithmic reverb (Schroeder/Moorer: 8 combs with damping + 4 allpasses) ----------------
struct ReverbProc : FxBase {
    static constexpr int NC = 8, NA = 4;
    static constexpr double COMB_MS[NC] = {25.31, 26.94, 28.96, 30.75, 32.24, 33.81, 35.31, 36.67};
    static constexpr double AP_MS[NA] = {12.61, 10.00, 7.73, 5.10};
    struct Line { std::vector<float> b; std::uint32_t len = 1, p = 0; };
    Line comb[2][NC], ap[2][NA];
    double comb_lp[2][NC] = {};
    std::vector<float> pre;  std::uint32_t pre_len = 0, pre_p = 0;
    double cur_size = -1;
    ReverbProc() {
        def(DKPAS_P_REV_DECAY, 2.0f); def(DKPAS_P_REV_PREDELAY, 10); def(DKPAS_P_REV_DAMP, 0.4f); def(DKPAS_P_REV_MIX, 0.3f);
        def(DKPAS_P_REV_SIZE, 1.0f); def(DKPAS_P_REV_WIDTH, 1.0f);
    }
    bool range(std::uint32_t id, float v) const override {
        switch (id) {
            case DKPAS_P_REV_DECAY: return v >= 0.1f && v <= 30;
            case DKPAS_P_REV_PREDELAY: return v >= 0 && v <= 500;
            case DKPAS_P_REV_DAMP: case DKPAS_P_REV_MIX: return v >= 0 && v <= 1;
            case DKPAS_P_REV_SIZE: return v >= 0.3f && v <= 1.5f;
            case DKPAS_P_REV_WIDTH: return v >= 0 && v <= 1;
            default: return false;
        }
    }
    bool alloc() override {
        for (int s = 0; s < 2; ++s) {
            for (int k = 0; k < NC; ++k) comb[s][k].b.assign((std::size_t)(0.0400 * 1.5 * sr) + 64, 0.0f);
            for (int k = 0; k < NA; ++k) ap[s][k].b.assign((std::size_t)(0.0130 * sr) + 64, 0.0f);
        }
        pre.assign((std::size_t)(0.5 * sr) + 2, 0.0f);
        reset();
        return true;
    }
    void reset() override {
        for (int s = 0; s < 2; ++s) {
            for (auto& l : comb[s]) { std::fill(l.b.begin(), l.b.end(), 0.0f); l.p = 0; }
            for (auto& l : ap[s]) { std::fill(l.b.begin(), l.b.end(), 0.0f); l.p = 0; }
            std::fill(comb_lp[s], comb_lp[s] + NC, 0.0);
        }
        std::fill(pre.begin(), pre.end(), 0.0f); pre_p = 0;
        cur_size = -1;
    }
    std::uint32_t tail() const override { return (std::uint32_t)((ps.v[DKPAS_P_REV_DECAY] * 1.2 + 0.001 * ps.v[DKPAS_P_REV_PREDELAY]) * sr); }
    void configure() {
        const double size = ps.v[DKPAS_P_REV_SIZE];
        for (int s = 0; s < 2; ++s) {
            const double spread = s ? 0.00052 : 0.0;   // stereo decorrelation (23 samples at 44.1 kHz)
            for (int k = 0; k < NC; ++k)
                comb[s][k].len = std::clamp<std::uint32_t>((std::uint32_t)((COMB_MS[k] * 0.001 * size + spread) * sr), 1,
                                                            (std::uint32_t)comb[s][k].b.size() - 1);
            for (int k = 0; k < NA; ++k)
                ap[s][k].len = std::clamp<std::uint32_t>((std::uint32_t)((AP_MS[k] * 0.001 + spread) * sr), 1,
                                                          (std::uint32_t)ap[s][k].b.size() - 1);
        }
        cur_size = size;
    }
    void process(ProcessContext& c) override {
        if (!c.in) return;
        run(c, [&](std::uint32_t a, std::uint32_t b) {
            if (cur_size != ps.v[DKPAS_P_REV_SIZE]) configure();
            const double rt60 = ps.v[DKPAS_P_REV_DECAY], damp = ps.v[DKPAS_P_REV_DAMP], mix = ps.v[DKPAS_P_REV_MIX];
            pre_len = std::min<std::uint32_t>((std::uint32_t)(0.001 * ps.v[DKPAS_P_REV_PREDELAY] * sr), (std::uint32_t)pre.size() - 1);
            double g[2][NC];
            for (int s = 0; s < 2; ++s)
                for (int k = 0; k < NC; ++k) g[s][k] = std::pow(10.0, -3.0 * comb[s][k].len / (rt60 * sr));
            for (std::uint32_t i = a; i < b; ++i) {
                float mono = 0;
                for (std::uint32_t k = 0; k < c.channels; ++k) mono += c.in[k][i];
                mono *= 0.015f / (float)std::max(1u, c.channels);   // input attenuation (8 parallel combs)
                float x = mono;
                if (pre_len) { float t = pre[pre_p]; pre[pre_p] = mono; pre_p = (pre_p + 1) % pre_len; x = t; }
                float outs[2];
                for (int s = 0; s < 2; ++s) {
                    double acc = 0;
                    for (int k = 0; k < NC; ++k) {
                        Line& l = comb[s][k];
                        const float y = l.b[l.p];
                        comb_lp[s][k] = y * (1 - damp) + comb_lp[s][k] * damp;
                        l.b[l.p] = (float)(x + comb_lp[s][k] * g[s][k]);
                        l.p = (l.p + 1) % l.len;
                        acc += y;
                    }
                    double y = acc;
                    for (int k = 0; k < NA; ++k) {
                        Line& l = ap[s][k];
                        const double bo = l.b[l.p];
                        const double v = y + bo * 0.5;
                        l.b[l.p] = (float)v;
                        y = bo - v * 0.5;
                        l.p = (l.p + 1) % l.len;
                    }
                    outs[s] = (float)y;
                }
                const double wdt = ps.v[DKPAS_P_REV_WIDTH];      // wet stereo width (mid/side)
                const double mid = 0.5 * (outs[0] + outs[1]), side = 0.5 * (outs[0] - outs[1]) * wdt;
                const double wet[2] = {mid + side, mid - side};
                for (std::uint32_t k = 0; k < c.channels; ++k)
                    c.out[k][i] = (float)(c.in[k][i] * (1 - mix) + wet[k & 1] * mix * 3.0);
            }
        });
    }
};
constexpr double ReverbProc::COMB_MS[];
constexpr double ReverbProc::AP_MS[];

// ---------------- FX-08 saturator (optional 4x oversampling) ----------------
struct SaturatorProc : FxBase {
    Oversampler4 os[MAX_CHANNELS];
    bool oversampled = false;
    SaturatorProc() { def(DKPAS_P_SAT_DRIVE, 6); def(DKPAS_P_SAT_OUT, 0); def(DKPAS_P_SAT_MIX, 1); def(DKPAS_P_SAT_MODE, 0); def(DKPAS_P_SAT_OVERSAMPLE, 1); }
    bool structural(std::uint32_t id) const override { return id == DKPAS_P_SAT_OVERSAMPLE; }
    bool range(std::uint32_t id, float v) const override {
        switch (id) {
            case DKPAS_P_SAT_DRIVE: return v >= 0 && v <= 48;
            case DKPAS_P_SAT_OUT: return v >= -48 && v <= 24;
            case DKPAS_P_SAT_MIX: return v >= 0 && v <= 1;
            case DKPAS_P_SAT_MODE: return v == 0 || v == 1 || v == 2 || v == 3 || v == 4;
            case DKPAS_P_SAT_OVERSAMPLE: return v == 1 || v == 4;
            default: return false;
        }
    }
    bool alloc() override { (void)Fir4x::get(); oversampled = ps.v[DKPAS_P_SAT_OVERSAMPLE] == 4; reset(); return true; }
    void reset() override { for (auto& o : os) o.reset(); }
    std::uint32_t latency() const override { return oversampled ? Oversampler4::LATENCY : 0; }
    // 0 tanh (symmetric), 1 hard clip, 2 asymmetric (tanh on the positive side, softer 2*tanh(x/2) below zero)
    static inline double shape(double x, int mode) {
        if (mode == 1) return std::clamp(x, -1.0, 1.0);
        if (mode == 2) return x >= 0 ? std::tanh(x) : 2.0 * std::tanh(0.5 * x);
        if (mode == 3) return x / (1.0 + std::fabs(x));
        if (mode == 4) return std::sin(x);                  // wavefolder: folds back beyond +-pi/2
        return std::tanh(x);
    }
    void process(ProcessContext& c) override {
        if (!c.in) return;
        run(c, [&](std::uint32_t a, std::uint32_t b) {
            const double drive = db2lin(ps.v[DKPAS_P_SAT_DRIVE]), out = db2lin(ps.v[DKPAS_P_SAT_OUT]);
            const double mix = ps.v[DKPAS_P_SAT_MIX];
            const int mode = (int)ps.v[DKPAS_P_SAT_MODE];
            for (std::uint32_t k = 0; k < c.channels; ++k)
                for (std::uint32_t i = a; i < b; ++i) {
                    const float x = c.in[k][i];
                    if (oversampled) {
                        float up[4];
                        os[k].up(x, up);
                        for (float& u : up) u = (float)shape(u * drive, mode);
                        const double y = os[k].down(up);
                        c.out[k][i] = (float)(y * out * mix + os[k].dry(x) * (1 - mix));
                    } else {
                        c.out[k][i] = (float)(shape(x * drive, mode) * out * mix + x * (1 - mix));
                    }
                }
        });
    }
};

// ---------------- FX-09 chorus / flanger ----------------
struct ChorusProc : FxBase {
    std::vector<float> buf; std::uint32_t size = 0, wp = 0;
    double phase = 0.0;
    ChorusProc() { def(DKPAS_P_CHO_RATE, 0.8f); def(DKPAS_P_CHO_DEPTH, 3); def(DKPAS_P_CHO_DELAY, 12); def(DKPAS_P_CHO_FEEDBACK, 0); def(DKPAS_P_CHO_MIX, 0.5f); def(DKPAS_P_CHO_SPREAD, 0.25f); }
    bool range(std::uint32_t id, float v) const override {
        switch (id) {
            case DKPAS_P_CHO_RATE: return v >= 0.01f && v <= 20;
            case DKPAS_P_CHO_DEPTH: return v >= 0 && v <= 20;
            case DKPAS_P_CHO_DELAY: return v >= 0.1f && v <= 50;
            case DKPAS_P_CHO_FEEDBACK: return v >= -0.95f && v <= 0.95f;
            case DKPAS_P_CHO_MIX: case DKPAS_P_CHO_SPREAD: return v >= 0 && v <= 1;
            default: return false;
        }
    }
    bool alloc() override { size = (std::uint32_t)(0.08 * sr) + 8; buf.assign((std::size_t)ch * size, 0.0f); reset(); return true; }
    void reset() override { std::fill(buf.begin(), buf.end(), 0.0f); wp = 0; phase = 0; }
    std::uint32_t tail() const override { return (std::uint32_t)(0.08 * sr); }
    void process(ProcessContext& c) override {
        if (!c.in) return;
        run(c, [&](std::uint32_t a, std::uint32_t b) {
            const double rate = ps.v[DKPAS_P_CHO_RATE], depth = 0.001 * ps.v[DKPAS_P_CHO_DEPTH] * sr;
            const double base = 0.001 * ps.v[DKPAS_P_CHO_DELAY] * sr, fb = ps.v[DKPAS_P_CHO_FEEDBACK];
            const double mix = ps.v[DKPAS_P_CHO_MIX], spread = ps.v[DKPAS_P_CHO_SPREAD];
            for (std::uint32_t i = a; i < b; ++i) {
                for (std::uint32_t k = 0; k < c.channels; ++k) {
                    const double ph = phase + (k & 1 ? spread : 0.0);
                    const double d = std::clamp(base + depth * 0.5 * (1.0 + std::sin(2 * PI * ph)), 1.0, (double)size - 3);
                    double rp = (double)wp - d; if (rp < 0) rp += size;
                    const std::uint32_t i0 = (std::uint32_t)rp; const double fr = rp - i0;
                    float* bk = buf.data() + (std::size_t)k * size;
                    const double wet = bk[i0] * (1 - fr) + bk[(i0 + 1) % size] * fr;
                    bk[wp] = (float)(c.in[k][i] + fb * wet);
                    c.out[k][i] = (float)(c.in[k][i] * (1 - mix) + wet * mix);
                }
                wp = (wp + 1) % size;
                phase += rate / sr; if (phase >= 1.0) phase -= 1.0;
            }
        });
    }
};

// ---------------- FX-10 filter (TPT SVF with LFO) ----------------
struct FilterFxProc : FxBase {
    double ic1[MAX_CHANNELS] = {}, ic2[MAX_CHANNELS] = {};
    double phase = 0.0;
    FilterFxProc() { def(DKPAS_P_FLT_MODE, 0); def(DKPAS_P_FLT_CUTOFF, 1000); def(DKPAS_P_FLT_RES, 0.7071f); def(DKPAS_P_FLT_LFO_RATE, 0.5f); def(DKPAS_P_FLT_LFO_DEPTH, 0); def(DKPAS_P_FLT_MIX, 1); def(DKPAS_P_FLT_DRIVE, 0); }
    bool range(std::uint32_t id, float v) const override {
        switch (id) {
            case DKPAS_P_FLT_MODE: return v == 0 || v == 1 || v == 2 || v == 3;
            case DKPAS_P_FLT_CUTOFF: return v >= 10 && v <= 24000;
            case DKPAS_P_FLT_RES: return v >= 0.1f && v <= 30;
            case DKPAS_P_FLT_LFO_RATE: return v >= 0.01f && v <= 20;
            case DKPAS_P_FLT_LFO_DEPTH: return v >= 0 && v <= 6;
            case DKPAS_P_FLT_MIX: return v >= 0 && v <= 1;
            case DKPAS_P_FLT_DRIVE: return v >= 0 && v <= 24;
            default: return false;
        }
    }
    void reset() override { std::fill(ic1, ic1 + MAX_CHANNELS, 0.0); std::fill(ic2, ic2 + MAX_CHANNELS, 0.0); phase = 0; }
    void process(ProcessContext& c) override {
        if (!c.in) return;
        run(c, [&](std::uint32_t a, std::uint32_t b) {
            const int mode = (int)ps.v[DKPAS_P_FLT_MODE];
            const double q = ps.v[DKPAS_P_FLT_RES], k_ = 1.0 / q, mix = ps.v[DKPAS_P_FLT_MIX];
            const double depth = ps.v[DKPAS_P_FLT_LFO_DEPTH], rate = ps.v[DKPAS_P_FLT_LFO_RATE];
            for (std::uint32_t i = a; i < b; ++i) {
                double fc = ps.v[DKPAS_P_FLT_CUTOFF];
                if (depth > 0) fc *= std::pow(2.0, depth * std::sin(2 * PI * phase));
                fc = std::clamp(fc, 10.0, 0.49 * sr);
                const double g = std::tan(PI * fc / sr);
                const double a1 = 1.0 / (1.0 + g * (g + k_)), a2 = g * a1, a3 = g * a2;
                const double drv = ps.v[DKPAS_P_FLT_DRIVE] > 0 ? db2lin(ps.v[DKPAS_P_FLT_DRIVE]) : 0.0;
                for (std::uint32_t k = 0; k < c.channels; ++k) {
                    const double v0 = drv > 0 ? std::tanh(c.in[k][i] * drv) : (double)c.in[k][i];
                    const double v3 = v0 - ic2[k];
                    const double v1 = a1 * ic1[k] + a2 * v3;
                    const double v2 = ic2[k] + a2 * ic1[k] + a3 * v3;
                    ic1[k] = 2 * v1 - ic1[k];
                    ic2[k] = 2 * v2 - ic2[k];
                    double y;
                    switch (mode) {
                        case 1: y = v0 - k_ * v1 - v2; break;      // HP
                        case 2: y = v1; break;                      // BP (constant skirt)
                        case 3: y = v0 - k_ * v1; break;            // notch
                        default: y = v2; break;                     // LP
                    }
                    c.out[k][i] = (float)(y * mix + v0 * (1 - mix));
                }
                phase += rate / sr; if (phase >= 1.0) phase -= 1.0;
            }
        });
    }
};

// ---------------- FX-11 meter / analyzer: pass-through with a scope ring for the FFT view ----------------
struct MeterProc : FxBase {
    ScopeRing scope;
    bool range(std::uint32_t, float) const override { return false; }
    bool alloc() override { scope.init(8192); return true; }
    void process(ProcessContext& c) override {
        if (!c.in) return;
        for (std::uint32_t k = 0; k < c.channels; ++k) std::memcpy(c.out[k], c.in[k], c.n * sizeof(float));
        scope.push(c.out, c.channels, c.n);
        meter_out.update(c.out, c.channels, c.n);
    }
    ScopeRing* scope_ring() override { return &scope; }
};

std::unique_ptr<Processor> make_fx_processor(const char* type, double, std::uint32_t) {
    const std::string t = type;
    if (t == "fx.eq") return std::make_unique<EqProc>();
    if (t == "fx.comp") return std::make_unique<CompProc>();
    if (t == "fx.limiter") return std::make_unique<LimiterProc>();
    if (t == "fx.gate") return std::make_unique<GateProc>();
    if (t == "fx.delay") return std::make_unique<DelayFxProc>();
    if (t == "fx.reverb") return std::make_unique<ReverbProc>();
    if (t == "fx.saturator") return std::make_unique<SaturatorProc>();
    if (t == "fx.chorus") return std::make_unique<ChorusProc>();
    if (t == "fx.filter") return std::make_unique<FilterFxProc>();
    if (t == "fx.meter") return std::make_unique<MeterProc>();
    if (t == "fx.loudness") return make_loudness_processor();
    return nullptr;
}

} // namespace dkpas
