// dsp/delay.cpp — stateful integer-sample delay line (PDC + FX)
#include "dkpas/dsp.h"
#include <algorithm>
namespace dkpas {
void Delay::prepare(std::uint32_t ch, std::uint32_t) {
    channels = ch; wp = 0;
    for (std::uint32_t c = 0; c < 2; ++c) ring[c].assign(delay_samples > 0 ? delay_samples : 1, 0.0f);
}
void Delay::set_delay(std::uint32_t d) {
    delay_samples = d;
    for (std::uint32_t c = 0; c < 2; ++c) ring[c].assign(d > 0 ? d : 1, 0.0f);
    wp = 0;
}
void Delay::reset() {
    for (std::uint32_t c = 0; c < 2; ++c) std::fill(ring[c].begin(), ring[c].end(), 0.0f);
    wp = 0;
}
void Delay::process(Buffer& buf) {
    if (delay_samples == 0) return;
    std::uint32_t n = buf.frames;
    std::uint32_t ch = std::min(buf.channels, (std::uint32_t)2);
    std::uint32_t d = delay_samples;
    for (std::uint32_t i = 0; i < n; ++i) {
        for (std::uint32_t c = 0; c < ch; ++c) {
            Sample tmp = ring[c][wp];
            ring[c][wp] = buf.channel(c)[i];
            buf.channel(c)[i] = tmp;
        }
        wp = (wp + 1) % d;
    }
}
} // namespace dkpas
