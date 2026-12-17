// dsp/mixer.cpp — ADSR render
#include "dkpas/dsp.h"
#include <cmath>
#include <algorithm>
namespace dkpas {
void ADSR::render(Sample* out, std::uint32_t n, std::uint32_t gate_frames,
                  std::uint32_t release_frames) {
    std::uint32_t a = (std::uint32_t)std::max(1.0, attack * sample_rate);
    std::uint32_t d = (std::uint32_t)std::max(1.0, decay * sample_rate);
    std::uint32_t r = (std::uint32_t)std::max(1.0, release * sample_rate);
    std::uint32_t rel = (release_frames == 0) ? n : release_frames;
    double env = 0.0;
    for (std::uint32_t i = 0; i < n; ++i) {
        if (i < rel) {
            if (i < a) env = (double)i / a;
            else if (i < a + d) env = 1.0 - (1.0 - sustain) * (double)(i - a) / d;
            else env = sustain;
        } else {
            std::uint32_t rr = i - rel;
            env = (rr < r) ? sustain * (1.0 - (double)rr / r) : 0.0;
        }
        out[i] = (Sample)env;
    }
}
} // namespace dkpas
