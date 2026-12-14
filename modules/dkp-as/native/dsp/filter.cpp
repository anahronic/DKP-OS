// dsp/filter.cpp — TPT zero-delay SVF
#include "dkpas/dsp.h"
#include <algorithm>
#include <cmath>
#include <numbers>
namespace dkpas {
void Filter::set(double f, double q, FilterMode m, double sr) {
    cutoff = f; resonance = q; mode = m; sample_rate = sr; s1 = s2 = 0.0;
}
void Filter::process(Buffer& buf) {
    double wd = 2.0 * std::numbers::pi * cutoff;
    double t = 1.0 / sample_rate;
    double wa = (2.0 / t) * std::tan(wd * t / 2.0);
    double g = wa * t / 2.0;
    double k = 1.0 / std::max(0.1, std::min(20.0, resonance));
    std::uint32_t n = buf.frames;
    for (std::uint32_t c = 0; c < buf.channels; ++c) {
        Sample* ch = buf.channel(c);
        double l_s1 = s1, l_s2 = s2;
        for (std::uint32_t i = 0; i < n; ++i) {
            double v0 = ch[i];
            double v1 = (v0 - k * l_s1 - l_s2) / (1.0 + g * (g + k));
            double v2 = g * v1 + l_s2;
            l_s1 = g * v1 + v1 + l_s1;
            l_s2 = v2 + g * v1;
            double out = 0;
            switch (mode) {
                case FilterMode::LP: out = v2; break;
                case FilterMode::HP: out = v0 - k * l_s1 - v2; break;
                case FilterMode::BP: out = v1; break;
            }
            ch[i] = (Sample)out;
        }
        // state per-channel is shared in this simple impl; for multi-channel
        // independent state, the SVF would need per-channel s1/s2.
    }
    s1 = 0; s2 = 0;  // reset shared state for next block (offline-safe)
}
} // namespace dkpas
