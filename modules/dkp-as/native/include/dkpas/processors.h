// dkpas/processors.h — internal processor helpers and factories (DKP-DEV-011-R1).
#pragma once
#include "graph.h"
#include <atomic>
#include <memory>
#include <string>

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

// Plugin nodes (R1 stage D): attach to an out-of-process plugin host, map node parameter slots to plugin ids.
struct PluginHostLink {
    virtual ~PluginHostLink() = default;
    virtual bool attach(const char* path, std::string& err) = 0;
    virtual bool map_param(std::uint32_t slot, std::uint32_t plugin_id, double lo, double hi) = 0;
    virtual bool stats(std::uint64_t* misses, std::uint64_t* chunks) const = 0;
    virtual void clone_mapping(PluginHostLink* dst) const = 0;
};
std::unique_ptr<Processor> make_plugin_processor();

// R1-F: live loudness meter (fx.loudness). read(): momentary, short-term, integrated (LUFS), LRA (LU), max M, max S,
// true peak (dBTP), sample peak (dBFS), gating blocks, measured seconds. control(): 0 reset, 1 pause, 2 run.
// adopt(): a rebuilt graph continues the measurement of the node it replaces.
struct LoudnessHost {
    virtual ~LoudnessHost() = default;
    virtual void read(double* out10) const = 0;
    virtual void control(int op) = 0;
    virtual bool is_running() const = 0;
    virtual void adopt(const LoudnessHost* old) = 0;
};
std::unique_ptr<Processor> make_loudness_processor();

std::unique_ptr<Processor> make_basic_processor(const char* type, double sr, std::uint32_t channels);
std::unique_ptr<Processor> make_fx_processor(const char* type, double sr, std::uint32_t channels);
std::unique_ptr<Processor> make_instrument_processor(const char* type, double sr, std::uint32_t channels);
std::unique_ptr<Processor> make_delay_node(std::uint32_t samples, bool reports_latency);
std::unique_ptr<Processor> make_osc(double freq, int wave, double sr);

} // namespace dkpas
