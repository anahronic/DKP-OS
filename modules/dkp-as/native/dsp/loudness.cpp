// dsp/loudness.cpp — live 'EBU Mode' loudness meter (DKP-DEV-011-R1, stage F): ITU-R BS.1770 K-weighting designed
// for the sample rate, Momentary (400 ms) and Short-term (3 s) sliding windows on a 10 ms grid, Integrated with the
// -70 LUFS / -10 LU gates over 400 ms blocks every 100 ms, Loudness Range (Tech 3342: 3 s windows every 100 ms,
// -70 LUFS / -20 LU gates, 10th-95th percentile), max M / max S, sample peak and true peak (4x, 129-tap
// Kaiser-windowed sinc interpolator). Pass-through node. Integrated and LRA keep 0.01 LU histograms, so memory is
// bounded for any duration and nothing is allocated on the audio thread. Reset / pause / run come from the control
// thread through atomics.
#include "dkpas/graph.h"
#include "dkpas/processors.h"
#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstring>
#include <memory>
#include <numbers>
#include <vector>

namespace dkpas {

namespace {

constexpr double LOW = -70.0;          // histogram range (LUFS), 0.01 LU bins
constexpr double HIGH = 10.0;
constexpr int BINS = 8000;
constexpr int TP_K = 32;               // taps per phase of the true-peak interpolator
constexpr int TP_TAPS = 4 * TP_K + 1;

struct TpFilter {
    double h[TP_TAPS];
    TpFilter() {
        const double beta = 10.0;
        auto i0 = [](double x) { double s = 1, t = 1; for (int k = 1; k < 60; ++k) { t *= (x / (2 * k)) * (x / (2 * k)); s += t; } return s; };
        const double den = i0(beta);
        for (int n = 0; n < TP_TAPS; ++n) {
            const double m = n - (TP_TAPS - 1) / 2.0;
            const double x = m / 4.0;
            const double sinc = (m == 0) ? 1.0 : std::sin(std::numbers::pi * x) / (std::numbers::pi * x);
            const double r = m / ((TP_TAPS - 1) / 2.0);
            h[n] = sinc * i0(beta * std::sqrt(std::max(0.0, 1.0 - r * r))) / den;
        }
    }
    static const TpFilter& get() { static const TpFilter f; return f; }
};

inline int bin_of(double lufs) {
    int b = (int)std::floor((lufs - LOW) * 100.0);
    return std::clamp(b, 0, BINS - 1);
}
inline double lufs_of(double ms) { return ms > 0.0 ? -0.691 + 10.0 * std::log10(ms) : -200.0; }

struct Biquad {
    double b0 = 1, b1 = 0, b2 = 0, a1 = 0, a2 = 0, z1 = 0, z2 = 0;
    double run(double x) { const double y = b0 * x + z1; z1 = b1 * x - a1 * y + z2; z2 = b2 * x - a2 * y; return y; }
};

} // namespace

struct LoudnessProc : Processor, LoudnessHost {
    double sr = 48000.0;
    std::uint32_t ch = 2, sub = 480;
    std::vector<Biquad> f1, f2;
    std::vector<double> w;
    std::vector<std::array<double, 2 * TP_K + 2>> tph;   // per channel history (doubled ring)
    std::vector<std::uint32_t> tpp;
    // sub-block energies: ring of the last 300 (3 s)
    std::array<double, 300> ring{};
    std::uint32_t ring_n = 0, ring_p = 0, sub_count = 0;
    double acc = 0.0;
    std::uint32_t acc_n = 0;
    double sum40 = 0.0, sum300 = 0.0;
    // histograms
    std::vector<std::uint32_t> i_cnt, s_cnt;
    std::vector<double> i_e, s_e;
    double peak = 0.0, tp = 0.0, max_m = -200.0, max_s = -200.0;
    std::uint64_t gblocks = 0, frames = 0;
    // published
    std::atomic<double> p_m{-200.0}, p_s{-200.0}, p_i{-200.0}, p_lra{0.0}, p_maxm{-200.0}, p_maxs{-200.0};
    std::atomic<double> p_tp{0.0}, p_peak{0.0};
    std::atomic<std::uint64_t> p_blocks{0}, p_frames{0};
    std::atomic<bool> running{true}, reset_req{false};

    bool prepare(double s, std::uint32_t, std::uint32_t channels) override {
        sr = s; ch = channels;
        sub = std::max<std::uint32_t>(1, (std::uint32_t)std::lround(sr / 100.0));
        f1.assign(ch, Biquad{}); f2.assign(ch, Biquad{});
        {   // BS.1770 pre-filter and RLB high-pass, designed for this rate
            double f0 = 1681.974450955533, g = 3.999843853973347, q = 0.7071752369554196;
            double k = std::tan(std::numbers::pi * f0 / sr), vh = std::pow(10.0, g / 20.0), vb = std::pow(vh, 0.4996667741545416);
            double a0 = 1.0 + k / q + k * k;
            Biquad a{(vh + vb * k / q + k * k) / a0, 2.0 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0,
                     2.0 * (k * k - 1.0) / a0, (1.0 - k / q + k * k) / a0};
            f0 = 38.13547087602444; q = 0.5003270373238773;
            k = std::tan(std::numbers::pi * f0 / sr);
            double d = 1.0 + k / q + k * k;
            Biquad b{1.0, -2.0, 1.0, 2.0 * (k * k - 1.0) / d, (1.0 - k / q + k * k) / d};
            for (std::uint32_t c = 0; c < ch; ++c) { f1[c] = a; f2[c] = b; }
        }
        w.assign(ch, 1.0);
        if (ch == 5) { w[3] = w[4] = 1.41; }
        if (ch == 6) { w[3] = 0.0; w[4] = w[5] = 1.41; }
        tph.assign(ch, {});
        tpp.assign(ch, 0);
        i_cnt.assign(BINS, 0); s_cnt.assign(BINS, 0); i_e.assign(BINS, 0.0); s_e.assign(BINS, 0.0);
        clear();
        TpFilter::get();
        return true;
    }
    void clear() {
        for (auto& b : f1) b.z1 = b.z2 = 0.0;
        for (auto& b : f2) b.z1 = b.z2 = 0.0;
        for (auto& hst : tph) hst.fill(0.0);
        std::fill(tpp.begin(), tpp.end(), 0u);
        ring.fill(0.0); ring_n = ring_p = sub_count = 0; acc = 0.0; acc_n = 0; sum40 = sum300 = 0.0;
        std::fill(i_cnt.begin(), i_cnt.end(), 0u); std::fill(s_cnt.begin(), s_cnt.end(), 0u);
        std::fill(i_e.begin(), i_e.end(), 0.0); std::fill(s_e.begin(), s_e.end(), 0.0);
        peak = tp = 0.0; max_m = max_s = -200.0; gblocks = frames = 0;
        p_m = -200.0; p_s = -200.0; p_i = -200.0; p_lra = 0.0; p_maxm = -200.0; p_maxs = -200.0;
        p_tp = 0.0; p_peak = 0.0; p_blocks = 0; p_frames = 0;
    }
    void reset() override {}           // a transport seek does not reset a loudness measurement (explicit reset)
    bool param_ok(std::uint32_t, float) const override { return false; }

    double ring_at(std::uint32_t back) const { return ring[(ring_p + 300 - 1 - back) % 300]; }   // 0 = newest

    void integrated_and_lra() {
        // Integrated: absolute-gated mean energy, relative gate -10 LU
        double e = 0.0; std::uint64_t n = 0;
        for (int b = 0; b < BINS; ++b) { e += i_e[b]; n += i_cnt[b]; }
        if (n) {
            const int rb = bin_of(lufs_of(e / (double)n) - 10.0);
            double e2 = 0.0; std::uint64_t n2 = 0;
            for (int b = rb; b < BINS; ++b) { e2 += i_e[b]; n2 += i_cnt[b]; }
            p_i.store(n2 ? lufs_of(e2 / (double)n2) : -200.0, std::memory_order_relaxed);
        }
        // LRA: short-term values above -70 LUFS, relative gate -20 LU from their power mean, 10th-95th percentile
        double se = 0.0; std::uint64_t sn = 0;
        for (int b = 0; b < BINS; ++b) { se += s_e[b]; sn += s_cnt[b]; }
        if (sn) {
            const double integ = 10.0 * std::log10(se / (double)sn);
            const int rb = bin_of(integ - 20.0);
            std::uint64_t m = 0;
            for (int b = rb; b < BINS; ++b) m += s_cnt[b];
            if (m) {
                const std::uint64_t lo = (std::uint64_t)std::llround((double)(m - 1) * 0.10 + 1.0);
                const std::uint64_t hi = (std::uint64_t)std::llround((double)(m - 1) * 0.95 + 1.0);
                std::uint64_t cum = 0; double vlo = 0, vhi = 0; bool got_lo = false;
                for (int b = rb; b < BINS; ++b) {
                    cum += s_cnt[b];
                    const double v = LOW + (b + 0.5) / 100.0;
                    if (!got_lo && cum >= lo) { vlo = v; got_lo = true; }
                    if (cum >= hi) { vhi = v; break; }
                }
                p_lra.store(vhi - vlo, std::memory_order_relaxed);
            }
        }
    }

    void end_sub_block() {
        const double e = acc;
        acc = 0.0; acc_n = 0;
        if (ring_n >= 40) sum40 -= ring_at(39);
        if (ring_n >= 300) sum300 -= ring_at(299);
        ring[ring_p] = e;
        ring_p = (ring_p + 1) % 300;
        if (ring_n < 300) ++ring_n;
        sum40 += e; sum300 += e;
        ++sub_count;
        if ((sub_count & 1023) == 0) {      // re-sum: no drift of the running sums over hours
            sum40 = sum300 = 0.0;
            for (std::uint32_t k = 0; k < std::min<std::uint32_t>(ring_n, 300); ++k) {
                if (k < 40) sum40 += ring_at(k);
                sum300 += ring_at(k);
            }
        }
        const bool run = running.load(std::memory_order_relaxed);
        if (ring_n >= 40) {
            const double ms = std::max(0.0, sum40) / (40.0 * sub);
            const double m = lufs_of(ms);
            p_m.store(m, std::memory_order_relaxed);
            if (run && m > max_m) { max_m = m; p_maxm.store(m, std::memory_order_relaxed); }
            if (run && sub_count % 10 == 0 && m >= LOW) {          // gating block every 100 ms
                const int b = bin_of(m);
                i_cnt[b]++; i_e[b] += ms; ++gblocks;
            }
        }
        if (ring_n >= 300) {
            const double s = lufs_of(std::max(0.0, sum300) / (300.0 * sub));
            p_s.store(s, std::memory_order_relaxed);
            if (run && s > max_s) { max_s = s; p_maxs.store(s, std::memory_order_relaxed); }
            if (run && sub_count % 10 == 0 && s >= LOW) {
                const int b = bin_of(s);
                s_cnt[b]++; s_e[b] += std::pow(10.0, s / 10.0);
            }
        }
        if (run && sub_count % 10 == 0) { integrated_and_lra(); p_blocks.store(gblocks, std::memory_order_relaxed); }
    }

    void process(ProcessContext& c) override {
        if (reset_req.exchange(false, std::memory_order_acq_rel)) clear();
        if (!c.in) return;
        for (std::uint32_t k = 0; k < c.channels; ++k) std::memcpy(c.out[k], c.in[k], c.n * sizeof(float));
        const TpFilter& tf = TpFilter::get();
        const bool run = running.load(std::memory_order_relaxed);
        const std::uint32_t nch = std::min(ch, c.channels);
        for (std::uint32_t i = 0; i < c.n; ++i) {
            double e = 0.0;
            for (std::uint32_t k = 0; k < nch; ++k) {
                const double x = c.in[k][i];
                const double y = f2[k].run(f1[k].run(x));
                e += w[k] * y * y;
                if (run) {
                    peak = std::max(peak, std::fabs(x));
                    auto& hst = tph[k];                                  // doubled ring: contiguous window
                    std::uint32_t& p = tpp[k];
                    hst[p] = x; hst[p + TP_K + 1] = x;
                    p = (p + 1) % (TP_K + 1);
                    for (int ph = 0; ph < 4; ++ph) {
                        double a = 0.0;
                        for (int j = 0; j < TP_K + (ph == 0 ? 1 : 0); ++j)
                            a += tf.h[ph + 4 * j] * hst[p + TP_K - j];
                        tp = std::max(tp, std::fabs(a));
                    }
                }
            }
            acc += e;
            if (++acc_n == sub) end_sub_block();
        }
        if (run) frames += c.n;
        p_tp.store(tp, std::memory_order_relaxed);
        p_peak.store(peak, std::memory_order_relaxed);
        p_frames.store(frames, std::memory_order_relaxed);
    }

    // LoudnessHost (control thread)
    void read(double* out10) const override {
        out10[0] = p_m.load(); out10[1] = p_s.load(); out10[2] = p_i.load(); out10[3] = p_lra.load();
        out10[4] = p_maxm.load(); out10[5] = p_maxs.load();
        const double t = p_tp.load(), pk = p_peak.load();
        out10[6] = t > 0 ? 20.0 * std::log10(t) : -200.0;
        out10[7] = pk > 0 ? 20.0 * std::log10(pk) : -200.0;
        out10[8] = (double)p_blocks.load();
        out10[9] = (double)p_frames.load() / sr;
    }
    void control(int op) override {
        if (op == 0) reset_req.store(true, std::memory_order_release);
        else running.store(op == 2, std::memory_order_release);
    }
    bool is_running() const override { return running.load(); }
    // audio thread, at a graph swap: take over the old node's measurement (same channel count and rate)
    void adopt(const LoudnessHost* o) override {
        const auto* old = dynamic_cast<const LoudnessProc*>(o);
        if (!old || old->ch != ch || old->sr != sr) return;
        f1 = old->f1; f2 = old->f2;                     // same sizes: element copies, no allocation
        for (std::uint32_t k = 0; k < ch; ++k) tph[k] = old->tph[k];
        std::copy(old->tpp.begin(), old->tpp.end(), tpp.begin());
        ring = old->ring; ring_n = old->ring_n; ring_p = old->ring_p; sub_count = old->sub_count;
        acc = old->acc; acc_n = old->acc_n; sum40 = old->sum40; sum300 = old->sum300;
        std::copy(old->i_cnt.begin(), old->i_cnt.end(), i_cnt.begin());
        std::copy(old->s_cnt.begin(), old->s_cnt.end(), s_cnt.begin());
        std::copy(old->i_e.begin(), old->i_e.end(), i_e.begin());
        std::copy(old->s_e.begin(), old->s_e.end(), s_e.begin());
        peak = old->peak; tp = old->tp; max_m = old->max_m; max_s = old->max_s; gblocks = old->gblocks;
        frames = old->frames;
        running.store(old->running.load());
        p_m.store(old->p_m.load()); p_s.store(old->p_s.load()); p_i.store(old->p_i.load());
        p_lra.store(old->p_lra.load()); p_maxm.store(old->p_maxm.load()); p_maxs.store(old->p_maxs.load());
        p_tp.store(old->p_tp.load()); p_peak.store(old->p_peak.load()); p_blocks.store(old->p_blocks.load());
        p_frames.store(old->p_frames.load());
    }
};

std::unique_ptr<Processor> make_loudness_processor() { return std::make_unique<LoudnessProc>(); }

} // namespace dkpas
