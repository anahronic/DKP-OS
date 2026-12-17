#include "check.h"
// tests/test_dsp.cpp — oscillator frequency, gain/pan, delay impulse
#include "dkpas/dsp.h"
#include "dkpas/graph.h"
#include <algorithm>
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <numbers>
using namespace dkpas;

static double peak_freq(const Sample* x, uint32_t n, double sr) {
    // naive DFT peak (n small)
    double best = 0; int best_k = 0;
    for (int k = 1; k < (int)(n/2); ++k) {
        double re = 0, im = 0;
        for (uint32_t i = 0; i < n; ++i) {
            double a = 2.0 * std::numbers::pi * k * i / n;
            re += x[i] * std::cos(a);
            im += x[i] * std::sin(a);
        }
        double mag = std::sqrt(re*re + im*im);
        if (mag > best) { best = mag; best_k = k; }
    }
    return (double)best_k * sr / n;
}

int main() {
    // oscillator sine 440 Hz
    Oscillator osc; osc.set(440.0, 48000.0, WaveType::Sine);
    Sample buf[48000];
    osc.render(buf, 48000);
    double f = peak_freq(buf, 48000, 48000.0);
    CHECK(std::fabs(f - 440.0) < 2.0);
    printf("osc sine 440 -> %.2f Hz OK\n", f);

    // gain -6 dB with pan center (constant-power 0.707 per side)
    Buffer g(2, 1024);
    for (uint32_t i = 0; i < 1024; ++i) { g.channel(0)[i] = 0.5f; g.channel(1)[i] = 0.5f; }
    Gain gn; gn.gain_linear = std::pow(10.0f, -6.0206f/20.0f); gn.pan = 0.0f;
    gn.process(g);
    // 0.5 (input) * 0.5 (gain -6dB) * cos(pi/4) (pan center) = 0.1768
    float expected = 0.5f * 0.5f * (float)std::cos(std::numbers::pi/4);
    CHECK(std::fabs(g.channel(0)[0] - expected) < 1e-3);
    printf("gain -6dB pan center OK\n");

    // delay impulse at 128
    Delay d; d.channels = 2; d.set_delay(128); d.prepare(2, 48000);
    Buffer db(2, 1024); std::fill(db.data.begin(), db.data.end(), 0.0f);
    db.channel(0)[0] = 1.0f; db.channel(1)[0] = 1.0f;
    d.process(db);
    int peak = 0;
    for (uint32_t i = 0; i < 1024; ++i) if (std::fabs(db.channel(0)[i]) > 0.5f) { peak = (int)i; break; }
    CHECK(peak == 128);
    printf("delay impulse at %d OK\n", peak);

    printf("test_dsp: PASS\n");
    return 0;
}
