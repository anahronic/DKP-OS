// dkpas/dsp.h — native DSP primitives (oscillator, gain, delay, filter, mixer).
// Reimplemented in C++ from the Python reference algorithms (not linked).
#pragma once
#include <algorithm>
#include <array>
#include <cstdint>
#include <vector>
#include <cmath>

namespace dkpas {

using Sample = float;
constexpr std::uint32_t MAX_CHANNELS = 8;

// A stereo (or mono) frame buffer: [channels][frames]
struct Buffer {
    std::uint32_t channels = 0;
    std::uint32_t frames = 0;
    std::uint32_t sample_rate = 48000;
    std::vector<Sample> data;  // size = channels * frames, interleaved per channel row
    Buffer() = default;
    Buffer(std::uint32_t ch, std::uint32_t n) : channels(ch), frames(n),
        data((std::size_t)ch * n, 0.0f) {}
    void resize(std::uint32_t ch, std::uint32_t n) {
        channels = ch; frames = n;
        data.assign((std::size_t)ch * n, 0.0f);
    }
    void clear() { std::fill(data.begin(), data.end(), 0.0f); }
    Sample* channel(std::uint32_t c) { return data.data() + (std::size_t)c * frames; }
    const Sample* channel(std::uint32_t c) const { return data.data() + (std::size_t)c * frames; }
};

// ---- Oscillator (bandlimited-ish sine; stateful phase) ----
enum class WaveType { Sine, Saw, Square, Triangle };

struct Oscillator {
    WaveType type = WaveType::Sine;
    double freq = 440.0;
    double phase = 0.0;
    double sample_rate = 48000.0;
    void set(double f, double sr, WaveType t) { freq = f; sample_rate = sr; type = t; phase = 0.0; }
    void reset() { phase = 0.0; }
    // render n samples into out (mono)
    void render(Sample* out, std::uint32_t n);
};

// ---- Gain (constant-power pan) ----
struct Gain {
    float gain_linear = 1.0f;
    float pan = 0.0f;  // -1..+1
    bool polarity_invert = false;
    void process(Buffer& buf);
};

// ---- State-variable filter (TPT zero-delay) ----
enum class FilterMode { LP, HP, BP };
struct Filter {
    FilterMode mode = FilterMode::LP;
    double cutoff = 1000.0;
    double resonance = 0.707;
    double sample_rate = 48000.0;
    double s1 = 0.0, s2 = 0.0;
    void set(double f, double q, FilterMode m, double sr);
    void reset() { s1 = s2 = 0.0; }
    void process(Buffer& buf);
};

// ---- Delay line (integer-sample, stateful; reports latency for PDC) ----
struct Delay {
    std::uint32_t delay_samples = 0;
    std::vector<Sample> ring[2];
    std::uint32_t wp = 0;
    std::uint32_t channels = 2;
    void prepare(std::uint32_t ch, std::uint32_t sr_unused);
    void set_delay(std::uint32_t d);
    std::uint32_t latency() const { return delay_samples; }
    void reset();
    void process(Buffer& buf);
};

// ---- ADSR envelope ----
struct ADSR {
    double attack = 0.01, decay = 0.1, sustain = 0.7, release = 0.2;
    double sample_rate = 48000.0;
    void render(Sample* out, std::uint32_t n, std::uint32_t gate_frames,
                std::uint32_t release_frames);
};

// ---- Mixer: sum a set of buffers into a destination ----
void mix_into(Buffer& dst, const Buffer& src, float gain = 1.0f);

// midi to freq
inline double midi_to_freq(int midi) {
    return 440.0 * std::pow(2.0, (midi - 69) / 12.0);
}

} // namespace dkpas
