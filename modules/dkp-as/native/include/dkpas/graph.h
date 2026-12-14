// dkpas/graph.h v0.3.0 — executable native graph with real bus wiring, PDC by
// DAG paths, and persistent polyphonic MIDI voices (AS-QA-003-04/05/08).
//
// All audio buffers, node DSP state, PDC delay lines, voice array, MIDI event
// scratch and meter arrays are PREALLOCATED on prepare. process_block does
// ZERO heap allocation (no vector growth, no new/malloc) — verified by the
// RT instrumentation (AS-QA-003-02/03).
#pragma once
#include "dsp.h"
#include "midi.h"
#include <array>
#include <atomic>
#include <cstdint>
#include <cstring>

namespace dkpas {

constexpr std::uint32_t MAX_NODES = 256;
constexpr std::uint32_t MAX_BUSES = 64;
constexpr std::uint32_t MAX_VOICES = 64;
constexpr std::uint32_t MAX_MIDI_EVENTS = 4096;
constexpr std::uint32_t MAX_BLOCK = 4096;

enum class NodeKind { Oscillator, Gain, Filter, Delay, Instrument, AudioClip, Sink, Input };

struct GraphNode {
    NodeKind kind = NodeKind::Gain;
    char id[64] = {0};
    char in_bus[64] = {0};   // empty = source
    char out_bus[64] = {0};  // where output goes
    float send_gain = 1.0f;
    Oscillator osc;
    Gain gain;
    Filter filter;
    Delay delay;
    float* clip_data = nullptr;
    std::uint32_t clip_ch = 0;
    std::uint32_t clip_frames = 0;
    std::uint32_t clip_start = 0;
    std::uint32_t clip_length = 0;
    std::uint32_t algo_latency = 0;     // reported for PDC
    std::uint32_t creative_latency = 0; // musical delay, NOT PDC-compensated
    std::uint32_t voice_pool_idx = 0;
    float* pdc_ring[2] = {nullptr, nullptr};
    std::uint32_t pdc_wp = 0;
    std::uint32_t pdc_delay = 0;
    // DKP OS (D4, AS8R-04): live parameters. key = FNV-1a of id (RT lookup without string compares);
    // targets are reached by a per-sample ramp over one block (no zipper noise, no graph swap, state kept).
    std::uint64_t key = 0;
    float gain_target = 1.0f;
    float pan_target = 0.0f;
    // FIX-08 track fader law: constant-power pan ALWAYS (-3 dB per side at centre). Off for internal gain nodes
    // (FX gain), which keep unity at centre. Set by the session compiler for track gain nodes.
    bool pan_law_always = false;
};

std::uint64_t node_key(const char* id);

struct Voice {
    bool active = false;
    std::uint8_t midi_note = 0;
    std::uint8_t channel = 0;
    double phase = 0.0;
    double freq = 0.0;
    float amp = 0.0f;
    enum class Stage { Off, Attack, Decay, Sustain, Release };
    Stage stage = Stage::Off;
    double env = 0.0;
    std::uint32_t stage_samples = 0;
};

struct BusBuffer {
    char name[64] = {0};
    std::uint32_t channels = 2;
    float* data = nullptr;
    bool written_this_block = false;
};

struct MidiScheduleFixed {
    std::array<ScheduledMidi, MAX_MIDI_EVENTS> events;
    std::uint32_t count = 0;
    void add(std::uint32_t sample, MidiEvent ev) {
        if (count < MAX_MIDI_EVENTS) { events[count++] = {sample, ev}; }
    }
    void sort();
};

struct CompiledGraphV2 {
    std::array<GraphNode, MAX_NODES> nodes;
    std::uint32_t node_count = 0;
    std::array<BusBuffer, MAX_BUSES> buses;
    std::uint32_t bus_count = 0;
    std::uint32_t channels = 2;
    std::uint32_t sample_rate = 48000;
    std::uint32_t block_size = 256;
    std::array<std::array<Voice, MAX_VOICES>, MAX_NODES> voice_pools;
    std::array<MidiScheduleFixed, MAX_NODES> midi_schedules;
    static constexpr std::uint32_t CLIP_POOL_FLOATS = 1024 * 1024 * 2;
    std::array<float, CLIP_POOL_FLOATS> clip_pool;
    std::uint32_t clip_pool_used = 0;
    std::array<std::uint32_t, MAX_NODES> order;
    std::uint32_t order_count = 0;
    std::array<std::uint32_t, MAX_NODES> path_latency;
    std::uint32_t max_path_latency = 0;
    bool valid = false;
    char error[256] = {0};
    // AS6R-05/6B/6D: pointer to the engine's interleaved input buffer for the
    // current block. Set by the engine before process_block; an Input node copies
    // it to its out_bus so capture/passthrough routes input -> output. nullptr when
    // no input is provided (the Input node then emits silence).
    const float* input_ptr = nullptr;
    // AS4R-02: ownership-transfer flag. Set when dkpas_engine_set_graph succeeds;
    // dkpas_graph_destroy refuses (handle invalidated) to prevent double-free.
    std::atomic<bool> engine_owned{false};

    bool prepare();
    int32_t bus_index(const char* name) const;
    int32_t add_node(const GraphNode& n);
    int32_t find_key(std::uint64_t key) const;   // D4: node index by key, -1 if absent (RT-safe)
    void process_block(std::uint64_t pos, std::uint32_t n, float* master_out_interleaved);
    // AS4R-03: reset mutable DSP runtime state (pdc rings, filter, voices, delay)
    // at a block boundary — called by the engine seek command, never concurrently
    // with process_block (seek is applied by the callback between blocks).
    void reset_runtime_state();
};

} // namespace dkpas
