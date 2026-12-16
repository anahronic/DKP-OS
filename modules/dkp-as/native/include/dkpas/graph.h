// dkpas/graph.h v3 (DKP-DEV-011-R1, R1-ENG) — executable mixing graph.
//
// A graph is a DAG of processor nodes connected through named buses. Every node reads at most one main input
// bus and one sidechain bus, writes (adds) into one output bus and optionally into auxiliary output buses.
// Tracks, inserts, pre/post-fader taps, sends, returns, groups, buses, sidechains and parallel chains are all
// expressed with this one mechanism by the session compiler.
//
// Plugin delay compensation (PDC) is computed for every merge point: the latency of a bus is the maximum
// arrival latency of its writers, and every writer that arrives earlier gets a compensating delay line. A node
// with a sidechain aligns its main and sidechain inputs before processing. The total graph latency (master) is
// reported to the render service and the recorder.
//
// Real-time contract: everything is allocated in prepare() on the control thread. process_block() performs no
// heap allocation or deallocation, takes no lock and does no I/O (verified by the RT instrumentation tests).
// Assets (audio data) are immutable, reference counted and shared between graphs, so a graph rebuild never
// copies audio; the last reference is always dropped by the reclaimer thread or the control thread.
#pragma once
#include "dsp.h"
#include "midi.h"
#include <array>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <memory>
#include <string>
#include <cmath>
#include <vector>

namespace dkpas {

constexpr std::uint32_t MAX_BLOCK = 4096;
constexpr std::uint32_t MAX_NODES = 4096;
constexpr std::uint32_t MAX_BUSES = 4096;
constexpr std::uint32_t MAX_MIDI_EVENTS = 1u << 20;   // per node schedule
constexpr std::uint32_t MAX_BLOCK_EVENTS = 1024;      // events delivered to one node in one block
constexpr std::uint32_t MAX_PARAMS = 96;              // parameter ids per processor
constexpr std::uint32_t MAX_AUX_OUT = 16;
constexpr std::uint32_t MAX_LATENCY = 1u << 20;       // per node, samples

std::uint64_t node_key(const char* id);

// ---- immutable audio asset (planar float32) ----
struct Asset {
    std::uint32_t channels = 0;
    std::uint64_t frames = 0;
    std::uint32_t sample_rate = 0;
    std::vector<float> data;  // planar: channel c at data[c * frames]
    const float* chan(std::uint32_t c) const { return data.data() + (std::size_t)c * frames; }
};
using AssetRef = std::shared_ptr<const Asset>;
AssetRef asset_lookup(std::uint64_t handle);   // control thread only

// ---- tempo map (for musical quantization, metronome and session launch) ----
struct TempoSeg {
    std::int64_t sample = 0;   // start of the segment
    double beat = 0.0;         // beats (quarter notes) elapsed at `sample`
    double bpm = 120.0;
    std::uint8_t num = 4, den = 4;
    double bar_beat = 0.0;     // beat at which a bar starts in this segment (bars counted from here)
};
struct TempoMap {
    std::vector<TempoSeg> segs;  // sorted by sample; never empty after prepare
    double beat_at(std::int64_t sample) const;
    std::int64_t sample_at(double beat) const;
    const TempoSeg& seg_at(std::int64_t sample) const;
    double beats_per_bar(std::int64_t sample) const;
    // first sample >= `from` that lies on a grid of `quant_beats` (0 = immediate, <0 = bars*(-q))
    std::int64_t next_boundary(std::int64_t from, double quant) const;
    // R1-E: tempo change from sample `at` on (later segments are replaced); RT-safe within the reserved capacity
    bool change_at(std::int64_t at, double bpm);
    // R1-E: the map already holds this change (a graph compiled from the project after the change was committed;
    // the project's tick arithmetic may put it within a sample or two of the live sample)
    bool has_change(std::int64_t at, double bpm, std::int64_t tol = 2) const {
        for (const auto& s : segs)
            if (s.sample >= at - tol && s.sample <= at + tol && std::abs(s.bpm - bpm) < 1e-9) return true;
        return false;
    }
    double sr = 48000.0;
    double ppq = 0.0;            // R1-E: the project's ticks per beat; live tempo changes land on this grid (0: any)
};

// ---- automation lane (absolute sample positions) ----
enum : std::uint8_t { AUTO_LINEAR = 0, AUTO_STEP = 1, AUTO_LINEAR_DB = 2 };
struct AutoPoint { std::int64_t pos; float value; std::uint8_t shape; };
struct AutoLane {
    std::uint32_t param = 0;
    std::vector<AutoPoint> pts;          // sorted by pos, at least one point
    std::uint32_t cursor = 0;            // RT: segment cursor
    std::atomic<bool> overridden{false}; // touch/latch: a manual value replaces the lane
    AutoLane() = default;
    AutoLane(const AutoLane& o) : param(o.param), pts(o.pts), cursor(o.cursor), overridden(o.overridden.load()) {}
    void seek(std::int64_t pos);
    void render(std::int64_t pos, std::uint32_t n, float* out);   // RT, sample accurate
};

struct Graph;
struct ScopeRing;
struct LiveRuntime;

// ---- Live (R1-E): session slots of a track, played by the same graph and transport as the arrangement ----
// A slot is an audio region (samples) or a MIDI clip (beats, follows the tempo map). The runtime state (what plays,
// what is queued, where it started) belongs to the engine (LiveRuntime) and survives graph rebuilds; the graph holds
// the slot contents and, per block, the segments computed from that state.
constexpr std::uint32_t LIVE_MAX_TRACKS = 256;
constexpr std::uint32_t LIVE_MAX_SLOTS = 256;
constexpr std::uint32_t LIVE_MAX_SEGS = 16;
constexpr std::uint32_t LIVE_MAX_BLOCK_EVENTS = 512;
enum : std::uint8_t { FOLLOW_NONE = 0, FOLLOW_STOP, FOLLOW_AGAIN, FOLLOW_NEXT, FOLLOW_PREV, FOLLOW_FIRST,
                      FOLLOW_LAST, FOLLOW_ANY, FOLLOW_OTHER };
struct LiveBeatEvent { double beat; MidiEvent ev; };
struct LiveSlot {
    bool valid = false;
    bool midi = false;
    // audio: region [src, src + len) of the asset; positions relative to the clip
    AssetRef asset;
    std::uint64_t src = 0, len = 0, start = 0, loop_start = 0, loop_end = 0, fade_in = 0, fade_out = 0;
    float gain = 1.0f, gl = 1.0f, gr = 1.0f;
    bool reverse = false;
    // midi: events by beat relative to the clip (sorted, note-offs first at equal beats)
    std::vector<LiveBeatEvent> events;
    double len_b = 4.0, start_b = 0.0, loop_start_b = 0.0, loop_end_b = 4.0;
    bool loop = true;
    // follow action after `follow_b` beats of playback (0 = none)
    double follow_b = 0.0;
    std::uint8_t follow = FOLLOW_NONE;
};
struct LiveSeg {
    std::int64_t a = 0, b = 0;            // [a, b) transport samples
    std::int32_t slot = -1;               // slot playing in this segment, -1 none
    std::int64_t start = 0;               // transport sample of the clip start (clip position = start marker)
    double start_beat = 0.0;
    std::int64_t fade_at = 0;             // the clip fades out over [fade_at - fade_len, fade_at)
    std::uint32_t fade_len = 0;
    bool owns = false;                    // the session owns the track: arrangement silent
    std::int64_t arr_out_at = 0;          // arrangement fades out over [arr_out_at - arr_out_len, arr_out_at)
    std::uint32_t arr_out_len = 0;
    std::int64_t arr_in_at = 0;           // arrangement fades in over [arr_in_at, arr_in_at + arr_in_len)
    std::uint32_t arr_in_len = 0;
};
struct LiveTrackDef {
    std::string id;
    std::uint64_t key = 0;                         // node_key(track id)
    std::string audio_id, midi_id, gate_id;        // launcher node, MIDI node (instrument), arrangement node
    std::int32_t audio_node = -1, midi_node = -1, gate_node = -1;
    std::vector<LiveSlot> slots;                   // by scene index
    std::uint32_t rt = 0xffffffffu;                // cached runtime index
    // per block
    std::array<LiveSeg, LIVE_MAX_SEGS> seg{};
    std::uint32_t nseg = 0;
    std::array<ScheduledMidi, LIVE_MAX_BLOCK_EVENTS> mev{};   // offsets relative to the block
    std::uint32_t nmev = 0;
    std::uint32_t mev_dropped = 0;
};

struct ProcessContext {
    std::int64_t pos = 0;           // transport sample of the first frame
    std::uint32_t n = 0;            // frames in this block
    std::uint32_t channels = 2;
    double sr = 48000.0;
    const float* const* in = nullptr;   // planar main input or nullptr
    const float* const* sc = nullptr;   // planar sidechain input or nullptr
    float* const* out = nullptr;        // planar output (zeroed)
    float* const* const* aux = nullptr; // aux[k] = planar aux output k (zeroed) or nullptr
    std::uint32_t n_aux = 0;
    const float* const* autom = nullptr;  // autom[param] = per-sample values, or nullptr if not automated
    const ScheduledMidi* events = nullptr;  // sorted, offsets relative to pos (sample field = offset)
    std::uint32_t n_events = 0;
    const float* engine_in = nullptr;   // interleaved engine input for this block (Input nodes)
    std::uint32_t engine_in_ch = 0;
    const Graph* graph = nullptr;
    bool playing = true;                // transport running (false: offline idle blocks still render tails)
    bool offline = false;               // offline render (export): out-of-process plugins are waited for
};

// Processor: one DSP unit. prepare() may allocate; everything else is RT-safe.
struct Processor {
    virtual ~Processor() = default;
    virtual bool prepare(double sr, std::uint32_t max_block, std::uint32_t channels) { return true; }
    virtual void reset() {}                          // hard reset (seek): clear all DSP state
    virtual void reposition(std::int64_t pos) {}     // transport jump (seek or loop wrap): source cursors
    virtual void process(ProcessContext& c) = 0;
    virtual std::uint32_t latency() const { return 0; }
    virtual std::uint32_t tail() const { return 0; }
    // parameters: set_param before prepare sets the initial value; during playback it is called on the audio
    // thread from the parameter queue and must only store a target (smoothing happens in process)
    virtual bool param_ok(std::uint32_t id, float v) const { return false; }
    virtual void set_param(std::uint32_t id, float v) {}
    virtual float get_param(std::uint32_t id) const { return 0.0f; }
    virtual bool wants_midi() const { return false; }
    virtual bool sample_accurate(std::uint32_t id) const { return false; }
    // meters: peak L/R, rms L/R of the last block (post processing); false if the processor has no meter
    virtual bool meter(float* out4) const { return false; }
    virtual bool is_source() const { return false; }  // renders without an input bus (clips, instruments)
    virtual bool structural(std::uint32_t id) const { return false; }  // fixed after prepare (e.g. latency)
    virtual ScopeRing* scope_ring() { return nullptr; }                // analyzer data for the FFT view
};

std::unique_ptr<Processor> make_processor(const char* type, double sr, std::uint32_t channels);

// planar ring delay line, allocated in prepare
struct DelayLine {
    std::vector<float> buf;   // channels * len
    std::uint32_t len = 0, ch = 0, wp = 0;
    void init(std::uint32_t channels, std::uint32_t delay);
    void clear();
    // delay `n` frames of planar `io` in place (len == 0 is a no-op)
    void process(float* const* io, std::uint32_t n);
};

struct Bus {
    std::string name;
    std::uint32_t channels = 2;
    std::vector<float> data;          // channels * MAX_BLOCK
    std::array<float*, MAX_CHANNELS> ptr{};
    std::uint32_t latency = 0;        // arrival latency (PDC) after prepare
};

struct Node {
    std::string id;
    std::uint64_t key = 0;
    std::string type;
    std::string in_name, sc_name, out_name;
    std::vector<std::string> aux_names;
    std::int32_t in_bus = -1, sc_bus = -1, out_bus = -1;
    std::vector<std::int32_t> aux_bus;
    std::unique_ptr<Processor> proc;
    std::vector<AutoLane> lanes;
    std::vector<ScheduledMidi> schedule;   // absolute sample in `sample`
    std::uint32_t sched_cursor = 0;
    // PDC
    std::uint32_t in_lat = 0, out_lat = 0, pdc = 0, in_comp = 0, sc_comp = 0;
    DelayLine pdc_line, in_line, sc_line;
    std::vector<DelayLine> aux_lines;
    // live MIDI delivered by the engine for this block (bounded)
    std::array<ScheduledMidi, 256> live{};
    std::uint32_t n_live = 0;
    // R1-E: Live roles of this node (index into Graph::live, -1 none)
    std::int32_t live_audio = -1, live_gate = -1, live_midi = -1;
    bool loudness = false;                 // R1-F: a loudness meter (continued across graph swaps)
};

struct Graph {
    std::uint32_t sample_rate = 48000;
    std::uint32_t channels = 2;
    std::uint32_t block_size = 256;
    std::vector<Node> nodes;
    std::vector<Bus> buses;
    std::vector<std::uint32_t> order;
    // R1-E: Live session slots (graph contents) and the engine runtime (set by the engine per block, else null)
    std::vector<LiveTrackDef> live;
    std::vector<double> scene_bpm;
    LiveRuntime* live_rt = nullptr;
    bool panic_block = false;                     // all-notes-off to every MIDI node at the start of this block
    std::vector<std::pair<std::uint64_t, std::uint32_t>> key_index;  // sorted for RT lookup
    TempoMap tempo;
    std::uint32_t total_latency = 0;   // latency at the "master" bus
    std::int32_t master_bus = -1;
    bool valid = false;
    char error[256] = {0};
    std::atomic<bool> engine_owned{false};
    const float* input_ptr = nullptr;  // set by the engine before each block
    std::uint32_t input_channels = 0;
    bool playing = true;
    bool offline = false;
    // scratch (prepare)
    std::vector<float> scratch;        // out, in-comp, sc-comp, aux, autom
    std::array<float*, MAX_CHANNELS> s_out{}, s_in{}, s_sc{};
    std::vector<std::array<float*, MAX_CHANNELS>> s_aux;
    std::vector<float**> s_aux_ptr;
    std::array<const float*, MAX_PARAMS> s_autom{};
    std::vector<float> autom_buf;      // MAX_PARAMS * MAX_BLOCK
    std::array<ScheduledMidi, MAX_BLOCK_EVENTS> s_events{};
    std::array<ScheduledMidi, MAX_BLOCK_EVENTS> s_events2{};

    std::int32_t add_node(const char* id, const char* type, const char* in_bus, const char* out_bus,
                          std::unique_ptr<Processor> proc);
    std::int32_t find(const char* id) const;          // control thread
    std::int32_t find_key(std::uint64_t key) const;   // RT safe (binary search)
    bool prepare();
    void process_block(std::int64_t pos, std::uint32_t n, float* master_out_interleaved);
    void reset_runtime_state();                       // seek: hard reset + reposition
    void reposition(std::int64_t pos);                // loop wrap: cursors only, tails continue
    bool fail(const char* fmt, ...);
};

// Legacy name kept for the engine and existing tests.
using CompiledGraphV2 = Graph;

} // namespace dkpas
