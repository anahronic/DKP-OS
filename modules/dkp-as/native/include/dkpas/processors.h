// dkpas/processors.h — internal processor helpers and factories (DKP-DEV-011-R1).
#pragma once
#include "graph.h"
#include <atomic>
#include <memory>

namespace dkpas {

// Last-block peak/RMS, written by the audio thread, read by the control thread (relaxed atomics).
struct BlockMeter {
    std::atomic<float> peak[2] = {0.0f, 0.0f};
    std::atomic<float> rms[2] = {0.0f, 0.0f};
    std::atomic<bool> clipped[2] = {false, false};
    void update(float* const* x, std::uint32_t ch, std::uint32_t n);
    void read(float* out4) const;
};

// Processors that hold timeline clips (clip player; session slots use their own interface).
struct ClipHost {
    virtual ~ClipHost() = default;
    virtual bool add_clip(AssetRef a, std::int64_t pos, std::uint64_t src, std::uint64_t len, float gain, float pan,
                          std::uint64_t fade_in, std::uint64_t fade_out, bool reverse) = 0;
};

// Processors that play samples (sampler zones, drum pads).
struct SampleHost {
    virtual ~SampleHost() = default;
    // slot: sampler zone index or drum pad index. lo/hi key and velocity range select the zone (sampler).
    virtual bool set_sample(std::uint32_t slot, AssetRef a, std::uint8_t root, std::uint8_t lo_key, std::uint8_t hi_key,
                            std::uint8_t lo_vel, std::uint8_t hi_vel) = 0;
};

std::unique_ptr<Processor> make_basic_processor(const char* type, double sr, std::uint32_t channels);
std::unique_ptr<Processor> make_fx_processor(const char* type, double sr, std::uint32_t channels);
std::unique_ptr<Processor> make_instrument_processor(const char* type, double sr, std::uint32_t channels);
std::unique_ptr<Processor> make_delay_node(std::uint32_t samples, bool reports_latency);
std::unique_ptr<Processor> make_osc(double freq, int wave, double sr);

} // namespace dkpas
