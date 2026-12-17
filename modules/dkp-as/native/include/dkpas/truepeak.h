// dkpas/truepeak.h (DKP-DEV-011-R1) — 4x oversampling for true-peak detection (ITU-R BS.1770-4 Annex 2 method)
// and for the saturator. The interpolator is a 65-tap Kaiser-windowed sinc Nyquist filter (zero crossings at
// every 4th tap), so phase 0 reproduces the input exactly and the detector delay is exactly 8 input samples.
#pragma once
#include <array>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <memory>
#include <numbers>

namespace dkpas {

struct Fir4x {
    static constexpr int TAPS = 65;          // symmetric, group delay 32 high-rate samples = 8 input samples
    static constexpr int DELAY = 8;
    double h[TAPS];
    Fir4x() {
        const double beta = 8.0;            // Kaiser window, ~80 dB stopband
        auto i0 = [](double x) { double s = 1, t = 1; for (int k = 1; k < 40; ++k) { t *= (x / (2 * k)) * (x / (2 * k)); s += t; } return s; };
        const double den = i0(beta);
        for (int n = 0; n < TAPS; ++n) {
            const double m = n - (TAPS - 1) / 2.0;          // -32..32
            const double x = m / 4.0;                       // cutoff at the input Nyquist (fs/2 of the input)
            const double sinc = (m == 0) ? 1.0 : std::sin(std::numbers::pi * x) / (std::numbers::pi * x);
            const double r = m / ((TAPS - 1) / 2.0);
            const double w = i0(beta * std::sqrt(std::max(0.0, 1.0 - r * r))) / den;
            h[n] = sinc * w;                                // gain 4 overall (interpolation by zero stuffing)
        }
    }
    static const Fir4x& get() { static const Fir4x f; return f; }
};

// Streaming 4x interpolator: push one input sample, get the 4 interpolated values around the sample that was
// pushed DELAY samples ago (phase 0 equals that sample).
struct Interp4 {
    std::array<double, 17> hist{};   // last 17 input samples
    int p = 0;
    void reset() { hist.fill(0.0); p = 0; }
    void push(float x, float* out4) {
        hist[p] = x;
        p = (p + 1) % 17;
        const Fir4x& f = Fir4x::get();
        for (int ph = 0; ph < 4; ++ph) {
            double acc = 0.0;
            // y[4j+ph] = sum_k h[k] * u[4j+ph-k], u = zero-stuffed input: only k with (ph-k) % 4 == 0 contribute
            for (int k = ph; k < Fir4x::TAPS; k += 4) {
                const int back = (k - ph) / 4;              // input index back from the newest sample
                const int idx = ((p - 1 - back) % 17 + 17) % 17;
                acc += f.h[k] * hist[idx];
            }
            out4[ph] = (float)acc;
        }
    }
};

struct TruePeakDetector {
    Interp4 ip;
    void reset() { ip.reset(); }
    // returns max |interpolated| for the sample pushed Fir4x::DELAY samples ago
    float push(float x) {
        float o[4];
        ip.push(x, o);
        float m = 0.0f;
        for (float v : o) m = std::fmax(m, std::fabs(v));
        return m;
    }
};

// 4x oversampler for nonlinear processing: up() -> process 4 samples -> down(). Total latency 16 input samples
// (interpolator 8 + decimator 8); dry() returns the input delayed by the same amount for wet/dry mixing.
struct Oversampler4 {
    static constexpr std::uint32_t LATENCY = 16;
    Interp4 ip;
    std::array<double, Fir4x::TAPS> dh{};   // decimator history at the high rate
    int dp = 0;
    std::array<float, LATENCY> dry_ring{};
    std::uint32_t dry_p = 0;
    void reset() { ip.reset(); dh.fill(0.0); dp = 0; dry_ring.fill(0.0f); dry_p = 0; }
    void up(float x, float* out4) { ip.push(x, out4); }
    float down(const float* in4) {
        const Fir4x& f = Fir4x::get();
        for (int k = 0; k < 4; ++k) { dh[dp] = in4[k]; dp = (dp + 1) % Fir4x::TAPS; }
        double acc = 0.0;
        for (int k = 0; k < Fir4x::TAPS; ++k) {
            const int idx = ((dp - 1 - k) % Fir4x::TAPS + Fir4x::TAPS) % Fir4x::TAPS;
            acc += f.h[k] * dh[idx];
        }
        return (float)(acc * 0.25);           // the prototype has gain 4
    }
    float dry(float x) { float t = dry_ring[dry_p]; dry_ring[dry_p] = x; dry_p = (dry_p + 1) % LATENCY; return t; }
};

// Mono scope ring for spectrum/oscilloscope views: written by the audio thread, copied by the control thread.
struct ScopeRing {
    std::unique_ptr<std::atomic<float>[]> buf;
    std::uint32_t size = 0;
    std::atomic<std::uint64_t> w{0};
    void init(std::uint32_t n) { buf.reset(new std::atomic<float>[n]); size = n; for (std::uint32_t i = 0; i < n; ++i) buf[i].store(0.0f); w.store(0); }
    void push(float* const* x, std::uint32_t ch, std::uint32_t n) {
        std::uint64_t k = w.load(std::memory_order_relaxed);
        for (std::uint32_t i = 0; i < n; ++i) {
            float s = 0.0f;
            for (std::uint32_t c = 0; c < ch; ++c) s += x[c][i];
            buf[(k + i) % size].store(s / (float)ch, std::memory_order_relaxed);
        }
        w.store(k + n, std::memory_order_release);
    }
    // copy the newest `n` samples (oldest first); returns the number copied
    std::uint32_t read(float* out, std::uint32_t n) const {
        if (!size) return 0;
        n = std::min(n, size / 2);
        std::uint64_t k = w.load(std::memory_order_acquire);
        if (k < n) n = (std::uint32_t)k;
        for (std::uint32_t i = 0; i < n; ++i) out[i] = buf[(k - n + i) % size].load(std::memory_order_relaxed);
        return n;
    }
};

} // namespace dkpas
