// dsp/oscillator.cpp
#include "dkpas/dsp.h"
#include <cmath>
#include <numbers>
namespace dkpas {
void Oscillator::render(Sample* out, std::uint32_t n) {
    const double two_pi = 2.0 * std::numbers::pi;
    const double inc = two_pi * freq / sample_rate;
    for (std::uint32_t i = 0; i < n; ++i) {
        switch (type) {
            case WaveType::Sine:
                out[i] = (Sample)std::sin(phase); break;
            case WaveType::Saw:
                out[i] = (Sample)(2.0 * (phase / two_pi - std::floor(0.5 + phase / two_pi))); break;
            case WaveType::Square:
                out[i] = (Sample)((std::fmod(phase / two_pi, 1.0) < 0.5) ? 1.0 : -1.0); break;
            case WaveType::Triangle: {
                double p = std::fmod(phase / two_pi, 1.0);
                out[i] = (Sample)(2.0 * std::fabs(2.0 * p - 1.0) - 1.0); break;
            }
        }
        phase += inc;
        if (phase > two_pi) phase -= two_pi;
    }
}
} // namespace dkpas
