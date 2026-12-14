// dsp/gain.cpp — gain + constant-power pan (FIX-08)
#include "dkpas/dsp.h"
#include <algorithm>
#include <cmath>
#include <numbers>
namespace dkpas {
void Gain::process(Buffer& buf) {
    float g = polarity_invert ? -gain_linear : gain_linear;
    std::uint32_t n = buf.frames;
    if (buf.channels >= 2) {
        // constant-power pan: angle = (pan+1)*pi/4
        double angle = (pan + 1.0f) * 0.25 * std::numbers::pi;
        float gl = (float)(std::cos(angle) * g);
        float gr = (float)(std::sin(angle) * g);
        Sample* l = buf.channel(0);
        Sample* r = buf.channel(1);
        for (std::uint32_t i = 0; i < n; ++i) { l[i] *= gl; r[i] *= gr; }
        for (std::uint32_t c = 2; c < buf.channels; ++c) {
            Sample* ch = buf.channel(c);
            for (std::uint32_t i = 0; i < n; ++i) ch[i] *= g;
        }
    } else {
        Sample* ch = buf.channel(0);
        for (std::uint32_t i = 0; i < n; ++i) ch[i] *= g;
    }
}
void mix_into(Buffer& dst, const Buffer& src, float gain) {
    std::uint32_t n = std::min(dst.frames, src.frames);
    std::uint32_t ch = std::min(dst.channels, src.channels);
    for (std::uint32_t c = 0; c < ch; ++c) {
        Sample* d = dst.channel(c);
        const Sample* s = src.channel(c);
        for (std::uint32_t i = 0; i < n; ++i) d[i] += s[i] * gain;
    }
}
} // namespace dkpas
