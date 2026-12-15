// core/live.h — Live session runtime (DKP-DEV-011-R1, stage E).
//
// The runtime is owned by the engine and survives graph rebuilds: which slot each track plays, where it started
// (transport sample and beat), what is queued and when, whether the session owns the track (arrangement silent).
// Commands arrive from the control thread through a bounded SPSC queue and are applied at block boundaries; every
// transition is computed at its exact sample (quantisation on the tempo map) and logged to a bounded event ring
// that the control thread drains (UI state, capture into the arrangement, tests).
//
// Real-time contract: no allocation, no lock and no I/O on the audio thread. Fixed arrays only.
#pragma once
#include "dkpas/graph.h"
#include "spsc.h"
#include <array>
#include <atomic>
#include <cstdint>
#include <mutex>

namespace dkpas {

enum : std::uint8_t {
    LIVE_OP_LAUNCH = 1, LIVE_OP_STOP = 2, LIVE_OP_SCENE = 3, LIVE_OP_STOP_ALL = 4, LIVE_OP_BACK = 5,
    LIVE_OP_PANIC = 6, LIVE_OP_TEMPO = 7, LIVE_OP_TEMPO_COMMIT = 8, LIVE_OP_CANCEL = 9, LIVE_OP_RESET = 10,
    LIVE_OP_CAPTURE_MIDI = 11
};
enum : std::uint32_t {
    LIVE_EV_QUEUED = 1, LIVE_EV_STARTED = 2, LIVE_EV_STOPPED = 3, LIVE_EV_BACK = 4, LIVE_EV_TEMPO = 5,
    LIVE_EV_CANCELLED = 6, LIVE_EV_MIDI_IN = 7, LIVE_EV_FAILED = 8, LIVE_EV_ENDED = 9
};
enum : std::uint32_t { LIVE_FLAG_LEGATO = 1u };
enum : std::uint8_t { PEND_NONE = 0, PEND_LAUNCH = 1, PEND_STOP = 2, PEND_BACK = 3 };

struct LiveCmd {
    std::uint8_t op = 0;
    std::uint64_t key = 0;       // track (0 = all / not applicable)
    std::int32_t slot = -1;
    double quant = 0.0;          // 0 immediate, >0 beats, <0 bars
    std::uint32_t flags = 0;
    double bpm = 0.0;
    std::uint64_t seq = 0;
};

struct LiveEvt {
    std::uint32_t kind = 0;
    std::int32_t slot = -1;
    std::int64_t sample = 0;
    double beat = 0.0;           // TEMPO: bpm
    std::uint64_t key = 0;
    std::uint64_t seq = 0;
    std::uint32_t fade = 0;      // STOPPED: declick fade that ends at `sample`
    std::uint8_t midi[4] = {0, 0, 0, 0};
};

struct LiveTrackRT {
    std::uint64_t key = 0;
    std::int32_t playing = -1;
    std::int64_t start = 0;      // transport sample of the clip start
    double start_beat = 0.0;
    bool owns = false;
    // pending transition
    std::uint8_t pend = PEND_NONE;
    std::int32_t pend_slot = -1;
    std::int64_t pend_at = 0;
    double pend_quant = 0.0;
    std::uint32_t pend_fade = 0;
    bool pend_legato = false;
    bool pend_auto = false;      // follow action (recomputed from the clip start after a jump)
    std::uint64_t pend_seq = 0;
    // arrangement fade-in after "back to arrangement"
    std::int64_t arr_in_at = -1;
    std::uint32_t arr_in_len = 0;
    // active session notes (per channel, 128 bits)
    std::uint64_t notes[16][2] = {};
};

struct LiveRuntime {
    std::array<LiveTrackRT, LIVE_MAX_TRACKS> t{};
    std::uint32_t n = 0;
    SPSCRing<LiveCmd, 512> cmds;          // control -> audio (producers serialised by cmd_mu)
    std::mutex cmd_mu;
    std::uint64_t next_seq = 0;           // under cmd_mu
    SPSCRing<LiveEvt, 8192> evts;         // audio -> control (consumer serialised by evt_mu)
    std::mutex evt_mu;
    std::atomic<std::uint64_t> evt_dropped{0};
    std::atomic<std::uint64_t> mev_dropped{0};
    std::int64_t last_end = -1;           // audio: transport sample after the previous block
    std::uint64_t generation = ~0ull;     // audio: graph generation the defs were resolved for
    std::uint32_t declick = 96;           // samples (2 ms at 48 kHz, set from the engine rate)
    std::uint64_t rng = 0x9E3779B97F4A7C15ull;
    std::atomic<bool> capture_midi{false};
    struct TempoOverride { std::int64_t at; double bpm; };
    std::array<TempoOverride, 32> tempo{};
    std::uint32_t n_tempo = 0;

    LiveTrackRT* get(std::uint64_t key, bool create);
    void log(std::uint32_t kind, std::uint64_t key, std::int32_t slot, std::int64_t sample, double beat,
             std::uint64_t seq, std::uint32_t fade = 0);
};

// audio thread: at the start of each (sub-)block before Graph::process_block
void live_sync(Graph& g, LiveRuntime& rt, std::uint64_t generation, std::int64_t pos);
// audio thread: after the (sub-)block
inline void live_end(LiveRuntime& rt, std::int64_t end) { rt.last_end = end; }
// audio thread, Graph::process_block: segments and session MIDI of every Live track for [pos, pos + n)
void live_begin_block(Graph& g, std::int64_t pos, std::uint32_t n);
// audio thread, Graph::process_block: launcher audio / arrangement gate / ownership test
void live_render_audio(const Graph& g, const LiveTrackDef& d, std::int64_t pos, std::uint32_t n, float* const* out,
                       std::uint32_t ch);
void live_gate(const LiveTrackDef& d, std::int64_t pos, std::uint32_t n, float* const* out, std::uint32_t ch);
bool live_owned(const LiveTrackDef& d, std::int64_t t);

} // namespace dkpas
