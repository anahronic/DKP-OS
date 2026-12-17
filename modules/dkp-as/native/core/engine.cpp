// core/engine.cpp v0.5.0 — RT-safe graph lifecycle (AS4R-01..08).
//
// Graph ownership protocol: prepared -> pending -> active -> retired -> destroyed,
// each object destroyed exactly once.
//   - pending ring (SPSC, CAP=4): control thread pushes a prepared graph;
//     callback pops at the block boundary. If full -> DKPAS_ERR_BUSY (backpressure,
//     no owner lost, no overwrite). AS4R-02.
//   - active: std::atomic<CompiledGraphV2*>; callback reads with acquire. AS4R-01.
//   - retire ring (SPSC, CAP=64): callback pushes the previous active (NO free in
//     the callback — AS4R-01); a dedicated reclaimer thread pops and frees. If full
//     (reclaimer stalled) the callback holds the old graph in a 1-slot deferred
//     pointer and retries next block — owner never lost, callback never blocks.
//   - seek ring (SPSC, CAP=4): control pushes a seek command; callback applies it
//     at the block boundary (position + reset_runtime_state), never concurrently
//     with process_block. AS4R-03.
// Metrics: cb_us is SPSC (callback sole writer, control sole reader) with atomic
// write_idx (release/acquire); max_us derived from the sorted snapshot. AS4R-04.
// ABI: all inputs validated before buffer access; invalid calls do not advance
// position, change state or touch memory. AS4R-05/06/07.
// No C++ exception crosses the C ABI boundary (all paths return typed status).
#include "dkpas/engine.h"
#include "dkpas/graph.h"
#include "dkpas/rt_guard.h"
#include "dkpas/wav_writer.h"
#include "dkpas/midi.h"
#include "dkpas/params.h"
#include "dkpas/processors.h"
#include "dkpas/truepeak.h"
#include "spsc.h"
#include "live.h"
#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <new>
#include <thread>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>
#include <numbers>

namespace dkpas {

enum class State : uint8_t { CREATED, PREPARED, OPEN, STOPPED, PLAYING, RECORDING, ERROR, CLOSED };

struct CaptureState;  // forward decl (defined after Engine; AS6-06 streaming capture)

// SPSC metric ring with per-slot sequence stamps (AS6R-04). The callback is the
// sole producer; get_rt_metrics is the sole consumer. Each slot carries an
// atomic sequence counter: writer publishes seq=2k+1 (odd, "writing"), stores
// the value, then seq=2k+2 (even, "stable"). The reader reads seq (acquire); if
// odd it skips (torn); reads the value; re-reads seq; if unchanged the value is
// consistent. This is formally race-free under TSan — the producer can never
// overwrite a slot the reader is mid-copy on without the reader detecting the
// stamp change and discarding it. CAP=4096 is ample for p50..p99 over thousands
// of callbacks. The monotonic push counter is preserved for counts/overflow.
// DKP OS (D9, TSan): the value itself must be atomic too — a plain double read while the producer writes it is a
// data race under the C++ memory model even with the sequence stamps (TSan reported it in test_as6r_lifecycle).
// Correct seqlock (Boehm): relaxed atomic payload + release/acquire fences; lock-free, no allocation (RT-safe).
struct MetricSlot {
    std::atomic<double> us{0.0};
    std::atomic<uint64_t> seq{0};  // even = stable, odd = being written
};
static_assert(std::atomic<double>::is_always_lock_free, "metric ring must stay lock-free on the audio thread");
struct MetricRing {
    static constexpr uint32_t CAP = 4096;
    MetricSlot slots[CAP];
    std::atomic<uint64_t> push_count{0};  // total pushes (monotonic; may exceed CAP)
    void push(double v) {
        uint64_t k = push_count.fetch_add(1, std::memory_order_relaxed);
        uint32_t i = (uint32_t)(k % CAP);
        slots[i].seq.store(2 * k + 1, std::memory_order_relaxed);        // mark writing (odd)
        std::atomic_thread_fence(std::memory_order_release);
        slots[i].us.store(v, std::memory_order_relaxed);
        slots[i].seq.store(2 * k + 2, std::memory_order_release);        // publish (even)
    }
    // Collect up to `want` stable samples into `dst`; returns count collected.
    // Walks the last `min(push_count, CAP)` slots newest-first; skips torn slots.
    uint32_t snapshot(double* dst, uint32_t want) const {
        uint64_t total = push_count.load(std::memory_order_acquire);
        if (total == 0) return 0;
        uint64_t start = (total >= CAP) ? (total - CAP) : 0;
        uint32_t n = 0;
        for (uint64_t k = total; k > start && n < want; --k) {
            uint32_t i = (uint32_t)((k - 1) % CAP);
            uint64_t s0 = slots[i].seq.load(std::memory_order_acquire);
            if (s0 == 0 || (s0 & 1)) continue;                  // empty or being written
            double v = slots[i].us.load(std::memory_order_relaxed);
            std::atomic_thread_fence(std::memory_order_acquire);
            uint64_t s1 = slots[i].seq.load(std::memory_order_relaxed);
            if (s1 != s0) continue;                             // overwritten during read — discard
            dst[n++] = v;
        }
        return n;
    }
};

struct Engine {
    uint32_t sample_rate = 48000;
    uint16_t channels = 2;
    uint16_t block_size = 256;
    std::atomic<State> state{State::CREATED};
    std::atomic<int64_t> position{0};

    // Graph lifecycle (SPSC queues; no locks).
    std::atomic<CompiledGraphV2*> active{nullptr};
    SPSCRing<CompiledGraphV2*, 4> pending;       // control -> callback
    SPSCRing<CompiledGraphV2*, 64> retire;       // callback -> reclaimer
    std::atomic<CompiledGraphV2*> deferred_retire{nullptr};  // overflow hold (never lost)
    SPSCRing<int64_t, 4> seek_cmds;              // control -> callback
    std::atomic<uint64_t> generation{0};

    // Reclaimer thread (control plane; never the callback).
    std::thread* reclaimer = nullptr;
    std::atomic<bool> reclaim_running{true};
    std::atomic<bool> reclaim_paused{false};  // test hook: pause draining (AS6R-03)

    // AS6R-02: quiescence barrier. cb_active is set true by the callback while a
    // process_block is in flight; stop()/seek(STOPPED) spin-wait (bounded) until it
    // is false so control-plane mutations never race an in-flight callback. The
    // callback NEVER waits on this flag — only control does.
    std::atomic<bool> cb_active{false};

    MetricRing cb_us;
    // D4: live parameter queue (control -> callback). The control side is serialised by param_mu (SPSC needs a
    // single producer); the callback only pops.
    struct ParamMsg { uint64_t key; uint64_t seq; int32_t param; float value; };
    SPSCRing<ParamMsg, 256> params;
    std::mutex param_mu;
    uint64_t param_next_seq = 0;                      // under param_mu
    std::atomic<uint64_t> param_applied_seq{0};
    std::atomic<uint64_t> param_dropped{0};
    std::atomic<uint64_t> deadline_misses{0};
    std::atomic<uint64_t> frames_in{0};
    std::atomic<uint64_t> frames_out{0};
    std::atomic<uint64_t> callbacks{0};
    // AS6R-06/6B: C++-side metering so the GUI can poll level during device-driven
    // Play without a Python transport loop. Updated each process_block.
    std::atomic<float> last_rms_l{0.0f}, last_rms_r{0.0f};

    std::thread* null_thread = nullptr;
    std::atomic<bool> null_running{false};
    float* master_buf = nullptr;
    float* input_buf = nullptr;
    double synth_phase = 0.0;
    int synth_mode = 0;
    // AS6-06 streaming capture state (nullptr when not armed).
    CaptureState* capture = nullptr;
    // AS8R-01 (DKP OS): devices bound to this engine. Shutdown stops and detaches them FIRST so no device
    // callback can call into a freed engine (control plane only; the callback never touches this).
    std::mutex dev_mu;
    std::vector<std::pair<void*, void (*)(void*)>> devices;
    // R1-ENG: transport loop (applied by the callback at the loop end, soft reposition: tails continue)
    std::atomic<int64_t> loop_start{0}, loop_end{0};
    std::atomic<bool> loop_on{false};
    std::atomic<uint64_t> loop_wraps{0};
    // R1-ENG: live MIDI (control -> callback), addressed to a node key; 0 = the MIDI target node
    struct LiveMidi { uint64_t key; dkpas_midi_event_t ev; };
    SPSCRing<LiveMidi, 1024> live_midi;
    std::mutex live_mu;                                   // serialises producers of live_midi
    std::atomic<uint64_t> midi_target{0};
    std::atomic<uint64_t> midi_dropped{0};
    // R1-ENG: parameter validators for the active graph: a fresh processor of the same type per node key, built on
    // the control thread from the graph before it is handed to the callback (never touches the live graph).
    std::unordered_map<uint64_t, std::unique_ptr<dkpas::Processor>> validators;   // under param_mu
    // R1-ENG: meters/latency/scope read the active graph under meter_mu; the reclaimer holds it while freeing graphs
    std::mutex meter_mu;
    std::atomic<bool> playing_flag{true};
    // R1-E: Live session runtime (survives graph rebuilds)
    LiveRuntime live;
};

// Global live-graph counter (AS6R-03 ownership accounting). Incremented on
// graph_create, decremented when destroy_graph frees one. After shutdown,
// live must be 0 (every created graph destroyed exactly once).
std::atomic<uint64_t> g_graphs_live{0};

// AS8R-01 (DKP OS): registry of live graph handles. dkpas_graph_destroy / set_graph check it before
// dereferencing, so a double destroy or a stale handle is a refused no-op instead of a use-after-free.
// Control plane only (create, reclaimer, shutdown); the RT callback never touches it.
std::mutex g_graph_mu;
static std::unordered_set<const void*>& graph_registry() {
    static std::unordered_set<const void*> s;
    return s;
}
static void graph_register(const void* g) {
    std::lock_guard<std::mutex> lk(g_graph_mu);
    graph_registry().insert(g);
}
static void graph_unregister(const void* g) {
    std::lock_guard<std::mutex> lk(g_graph_mu);
    graph_registry().erase(g);
}
static bool graph_live(const void* g) {
    std::lock_guard<std::mutex> lk(g_graph_mu);
    return graph_registry().count(g) > 0;
}

// AS6-06 streaming capture: a bounded SPSC ring (callback -> writer thread).
// The callback pushes interleaved input samples; a non-RT writer drains them to
// a WAV file. Overflow counts dropped frames (never fabricates silence). The
// file is written to <path>.tmp and atomically renamed on close (existing target
// preserved on failure). CAP ~2s at 48k stereo — enough to absorb writer stalls.
//
// AS7-10 (DEV-007 §6): EVERY fwrite/fflush/fseek/fclose return is checked. A
// short write (e.g. RLIMIT_FSIZE, ENOSPC) latches io_error; the writer stops
// writing but keeps draining the ring so the producer is not blocked; only
// fully-written samples are counted in `captured`. stop_capture returns a typed
// failure on any I/O error, does NOT rename the truncated tmp (the old target
// file is left unchanged), and keeps the recoverable .tmp for diagnostics.
struct CaptureState {
    static constexpr std::size_t CAP = 196608;  // ~2s @ 48k/2ch + slack
    SPSCRing<float, CAP> ring;
    std::FILE* fp = nullptr;
    std::string path, tmp_path;
    std::atomic<bool> active{false};
    std::atomic<uint64_t> dropped{0};     // dropped SAMPLES (overflow) — whole frames only (D6)
    std::atomic<uint64_t> captured{0};    // samples ACTUALLY written to disk
    // D6 (AS8R-06): engine position of the first captured frame (-1 = nothing captured yet); data bytes written
    // (bounded below the 4 GiB RIFF limit: the writer stops with DKPAS_ERR_OVERFLOW instead of a corrupt header)
    std::atomic<int64_t> start_frame{-1};
    uint64_t data_bytes = 0;
    std::atomic<bool> writer_paused{false};   // test hook (deterministic overflow), never set in production
    std::atomic<int> io_error{0};         // AS7-10: latched first I/O error (0=ok)
    std::thread* writer = nullptr;
    uint32_t sr = 48000; uint16_t ch = 2;
};

// Write a 44-byte WAV header with placeholder sizes (fixed on finalize).
// AS7-10: returns false (and latches nothing — caller decides) if any write
// fails, so start_capture can reject before recording begins.
static bool write_wav_header(std::FILE* fp, uint32_t sr, uint16_t ch, uint16_t bits) {
    if (!fp) return false;
    uint32_t byte_rate = sr * ch * (bits / 8);
    uint16_t block_align = ch * (bits / 8);
    uint32_t data_size = 0;  // placeholder
    if (std::fwrite("RIFF", 1, 4, fp) != 4) return false;
    uint32_t riff_size = 36 + data_size; if (std::fwrite(&riff_size, 4, 1, fp) != 1) return false;
    if (std::fwrite("WAVE", 1, 4, fp) != 4) return false;
    if (std::fwrite("fmt ", 1, 4, fp) != 4) return false;
    uint32_t fmt_size = 16; if (std::fwrite(&fmt_size, 4, 1, fp) != 1) return false;
    uint16_t pcm = 1; if (std::fwrite(&pcm, 2, 1, fp) != 1) return false;
    if (std::fwrite(&ch, 2, 1, fp) != 1) return false;
    if (std::fwrite(&sr, 4, 1, fp) != 1) return false;
    if (std::fwrite(&byte_rate, 4, 1, fp) != 1) return false;
    if (std::fwrite(&block_align, 2, 1, fp) != 1) return false;
    if (std::fwrite(&bits, 2, 1, fp) != 1) return false;
    if (std::fwrite("data", 1, 4, fp) != 4) return false;
    if (std::fwrite(&data_size, 4, 1, fp) != 1) return false;
    return true;
}

// Fix the RIFF/data sizes after the stream is complete. AS7-10: returns false
// on any seek/write failure.
static bool finalize_wav(std::FILE* fp, uint64_t captured_samples, uint16_t ch, uint16_t bits) {
    if (!fp) return false;
    uint32_t data_size = (uint32_t)(captured_samples * (bits / 8));
    uint32_t riff_size = 36 + data_size;
    if (std::fseek(fp, 4, SEEK_SET) != 0) return false;
    if (std::fwrite(&riff_size, 4, 1, fp) != 1) return false;
    if (std::fseek(fp, 40, SEEK_SET) != 0) return false;
    if (std::fwrite(&data_size, 4, 1, fp) != 1) return false;
    return true;
}

// AS7-10 / R1-B: the writer drains the ring in batches, converts to 24-bit PCM and writes each batch with ONE
// fwrite (the supplier wrote every 3-byte sample with its own unbuffered fwrite: ~96 000 system calls per second
// of stereo 48 kHz, which cannot keep up for long recordings). A short write (RLIMIT_FSIZE, ENOSPC) latches
// io_error; only complete samples that reached the file are counted; the writer keeps draining so the RT producer
// is never blocked and overflow is counted honestly in `dropped`.
static void capture_writer(CaptureState* c) {
    static constexpr std::size_t BATCH = 16384;                // samples per batch (~170 ms of stereo 48 kHz)
    std::vector<float> tmp(BATCH);
    std::vector<uint8_t> pcm(BATCH * 3);
    while (c->active.load(std::memory_order_acquire) || c->ring.size_approx() > 0) {
        if (c->writer_paused.load(std::memory_order_acquire) && c->active.load(std::memory_order_acquire)) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
            continue;
        }
        std::size_t n = 0;
        float f;
        while (n < BATCH && c->ring.pop(f)) tmp[n++] = f;
        if (n == 0) {
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
            continue;
        }
        if (c->io_error.load(std::memory_order_relaxed) != 0) continue;   // drain only after an error
        // D6: a 32-bit RIFF size cannot describe more than 4 GiB — stop with a typed error before the header
        // would overflow (no silent wrap-around)
        const uint64_t room = (0xFFFFFFFFull - 36 - c->data_bytes) / 3;
        std::size_t take = n;
        if (take > room) take = (std::size_t)room;
        for (std::size_t i = 0; i < take; ++i) {
            int32_t s = (int32_t)std::lround((double)tmp[i] * 8388607.0);
            if (s > 8388607) s = 8388607;
            if (s < -8388608) s = -8388608;
            pcm[i * 3] = (uint8_t)(s & 0xff);
            pcm[i * 3 + 1] = (uint8_t)((s >> 8) & 0xff);
            pcm[i * 3 + 2] = (uint8_t)((s >> 16) & 0xff);
        }
        const std::size_t wrote = take ? std::fwrite(pcm.data(), 1, take * 3, c->fp) : 0;
        const std::size_t whole = wrote / 3;
        c->data_bytes += wrote;
        if (whole > 0) c->captured.fetch_add(whole, std::memory_order_relaxed);
        if (wrote != take * 3) {
            c->io_error.store(DKPAS_ERR_DEVICE, std::memory_order_relaxed);   // short write: stop writing
        } else if (take < n) {
            c->io_error.store(DKPAS_ERR_OVERFLOW, std::memory_order_relaxed); // RIFF limit reached
        }
    }
    if (c->io_error.load(std::memory_order_relaxed) == 0) {
        std::fflush(c->fp);
    }
}

// Free a compiled graph's heap (bus data + pdc rings) then delete it.
// Called ONLY by the reclaimer thread or shutdown (never the callback). AS4R-01.
static void free_graph(CompiledGraphV2* g);
static void destroy_graph(CompiledGraphV2* g) {
    if (!g) return;
    graph_unregister(g);
    free_graph(g);
}
static void free_graph(CompiledGraphV2* g) {
    if (!g) return;
    delete g;                                    // v3: buses, delay lines, processors and asset refs are owned
    g_graphs_live.fetch_sub(1, std::memory_order_relaxed);
}

static void reclaimer_loop(Engine* e) {
    while (e->reclaim_running.load(std::memory_order_acquire)) {
        if (!e->reclaim_paused.load(std::memory_order_acquire)) {
            CompiledGraphV2* g = nullptr;
            while (e->retire.pop(g)) {
                std::lock_guard<std::mutex> lk(e->meter_mu);   // no meter/latency reader holds this graph
                destroy_graph(g);
            }
        }
        std::this_thread::sleep_for(std::chrono::microseconds(200));
    }
    // final drain on shutdown (ignores pause)
    CompiledGraphV2* g = nullptr;
    while (e->retire.pop(g)) destroy_graph(g);
}

} // namespace dkpas

using dkpas::Engine;
using dkpas::CompiledGraphV2;
using dkpas::State;
using dkpas::RTInstrument;
using dkpas::MidiEvent;
using dkpas::MidiKind;
using dkpas::destroy_graph;
using dkpas::reclaimer_loop;
using dkpas::CaptureState;
using dkpas::write_wav_header;
using dkpas::finalize_wav;
using dkpas::capture_writer;

// AS6R-02: control-plane quiescence barrier. Spin-wait (bounded by one block
// deadline) for any in-flight callback to leave process_block. Called only from
// the control thread (stop/seek-when-stopped); the callback never waits here.
static void wait_quiescent(Engine* e) {
    // Bound the wait to ~2 block periods so a wedged callback cannot hang control.
    for (int i = 0; i < 20000 && e->cb_active.load(std::memory_order_acquire); ++i)
        std::this_thread::yield();
}

// RAII guard: marks the callback in-flight for its lifetime so stop()/seek can
// wait for quiescence. Cleared on scope exit (every return path). AS6R-02.
struct CbActiveGuard {
    std::atomic<bool>& flag;
    CbActiveGuard(std::atomic<bool>& f) : flag(f) { flag.store(true, std::memory_order_release); }
    ~CbActiveGuard() { flag.store(false, std::memory_order_release); }
};

// Block-boundary graph swap (called by the callback, between blocks). Pops a
// pending graph, retires the previous active (to the retire ring — NO free here),
// publishes the new active. AS6R-03: if the retire ring is full AND the deferred
// overflow slot is occupied, do NOT pop a new pending (backpressure) — the swap
// is deferred to a later block. An owner is never overwritten/lost, and
// generation only increments for a revision that actually took effect.
static CompiledGraphV2* apply_pending_swap(Engine* e) {
    // First, try to flush any deferred-retire overflow from a prior block.
    CompiledGraphV2* deferred = e->deferred_retire.load(std::memory_order_relaxed);
    if (deferred) {
        if (e->retire.push(deferred))
            e->deferred_retire.store(nullptr, std::memory_order_relaxed);
        // else: retire still full; keep holding.
    }
    // AS6R-03: if the deferred slot is STILL occupied (retire saturated), we must
    // not pop a new pending — popping would exchange active and then have nowhere
    // to put the old owner except by overwriting deferred (loss). Defer the swap.
    if (e->deferred_retire.load(std::memory_order_relaxed) != nullptr) {
        e->deadline_misses.fetch_add(1, std::memory_order_relaxed);  // backpressure telemetry
        return e->active.load(std::memory_order_acquire);
    }
    CompiledGraphV2* newg = nullptr;
    if (!e->pending.pop(newg)) return e->active.load(std::memory_order_acquire);
    CompiledGraphV2* old = e->active.exchange(newg, std::memory_order_acq_rel);
    e->generation.fetch_add(1, std::memory_order_acq_rel);
    if (old && newg) {          // R1-F: loudness meters continue their measurement in the rebuilt graph
        for (auto& nd : newg->nodes) {
            if (!nd.loudness) continue;
            const int32_t oi = old->find_key(nd.key);
            if (oi >= 0 && old->nodes[oi].loudness)
                dynamic_cast<dkpas::LoudnessHost*>(nd.proc.get())->adopt(
                    dynamic_cast<const dkpas::LoudnessHost*>(old->nodes[oi].proc.get()));
        }
    }
    if (old) {
        if (!e->retire.push(old)) {
            // Deferred was empty (checked above), so we can safely hold the owner here.
            e->deferred_retire.store(old, std::memory_order_relaxed);
        }
    }
    return newg;
}

// Block-boundary seek (called by the callback, between blocks). AS4R-03.
static void apply_seek_cmds(Engine* e) {
    int64_t target;
    while (e->seek_cmds.pop(target)) {
        e->position.store(target, std::memory_order_release);
        CompiledGraphV2* g = e->active.load(std::memory_order_acquire);
        if (g && g->valid) { g->reset_runtime_state(); g->reposition(target); }
    }
}

// Deliver live MIDI to the addressed node (or the MIDI target, else the first node that accepts MIDI) with the
// event's sample offset inside this block. AS4R-07: the process() events argument is consumed too.
static int32_t deliver_live(CompiledGraphV2* g, uint64_t key, uint64_t target, const dkpas_midi_event_t& ev,
                            uint32_t frames, std::atomic<uint64_t>& dropped) {
    if (ev.kind > dkpas::MIDI_KIND_MAX || ev.channel > 15 || ev.data1 > 127 || ev.data2 > 127) { dropped++; return -1; }
    int32_t idx = -1;
    if (key) idx = g->find_key(key);
    else if (target) idx = g->find_key(target);
    if (idx < 0 && !key)
        for (uint32_t i = 0; i < g->nodes.size(); ++i) if (g->nodes[i].proc->wants_midi()) { idx = (int32_t)i; break; }
    if (idx < 0 || !g->nodes[idx].proc->wants_midi()) { dropped++; return -1; }
    dkpas::Node& nd = g->nodes[idx];
    if (nd.n_live >= nd.live.size()) { dropped++; return -1; }
    dkpas::ScheduledMidi sm;
    sm.sample = (int64_t)std::min<uint64_t>(ev.sample_offset, frames ? frames - 1 : 0);
    sm.ev.sample = sm.sample; sm.ev.kind = (dkpas::MidiKind)ev.kind; sm.ev.channel = ev.channel;
    sm.ev.data1 = ev.data1; sm.ev.data2 = ev.data2;
    // keep the per-node live list sorted by offset (insertion; bounded by 256)
    uint32_t k = nd.n_live;
    while (k > 0 && nd.live[k - 1].sample > sm.sample) { nd.live[k] = nd.live[k - 1]; --k; }
    nd.live[k] = sm;
    nd.n_live++;
    return idx;
}

// R1-E: live MIDI input is logged with its absolute sample for recording (session slot, arrangement capture)
static void log_midi_in(Engine* e, CompiledGraphV2* g, int32_t idx, const dkpas_midi_event_t& ev, uint32_t frames) {
    if (idx < 0 || !e->live.capture_midi.load(std::memory_order_relaxed)) return;
    dkpas::LiveEvt le;
    le.kind = dkpas::LIVE_EV_MIDI_IN;
    le.key = g->nodes[idx].key;
    le.sample = e->position.load(std::memory_order_relaxed) +
                (int64_t)std::min<uint64_t>(ev.sample_offset, frames ? frames - 1 : 0);
    le.midi[0] = ev.kind; le.midi[1] = ev.channel; le.midi[2] = ev.data1; le.midi[3] = ev.data2;
    if (!e->live.evts.push(le)) e->live.evt_dropped.fetch_add(1, std::memory_order_relaxed);
}

static void apply_live_midi(Engine* e, CompiledGraphV2* g, uint32_t frames, uint32_t n_events, const void* events) {
    if (!g || !g->valid) return;
    const uint64_t target = e->midi_target.load(std::memory_order_relaxed);
    Engine::LiveMidi m;
    for (uint32_t k = 0; k < 1024 && e->live_midi.pop(m); ++k) {
        m.ev.sample_offset = 0;                       // queued from the control thread: start of the next block
        log_midi_in(e, g, deliver_live(g, m.key, target, m.ev, frames, e->midi_dropped), m.ev, frames);
    }
    if (n_events && events) {
        const dkpas_midi_event_t* evs = (const dkpas_midi_event_t*)events;
        for (uint32_t k = 0; k < n_events; ++k)
            log_midi_in(e, g, deliver_live(g, 0, target, evs[k], frames, e->midi_dropped), evs[k], frames);
    }
}

extern "C" {

DKPAS_API uint64_t dkpas_api_version(void) { return DKPAS_API_VERSION; }

DKPAS_API dkpas_engine_t* dkpas_engine_create(uint32_t sr, uint16_t ch, uint16_t bs) {
    if (sr == 0 || sr > 768000 || ch == 0 || ch > 8 || bs == 0 || bs > dkpas::MAX_BLOCK) return nullptr;
    auto* e = new (std::nothrow) Engine();
    if (!e) return nullptr;
    e->sample_rate = sr; e->channels = ch; e->block_size = bs;
    e->live.declick = std::max<uint32_t>(1, (uint32_t)std::lround(0.002 * sr));   // R1-E: 2 ms switch fade
    e->state.store(State::CREATED);
    e->master_buf = (float*)std::malloc(sizeof(float) * ch * dkpas::MAX_BLOCK);
    e->input_buf = (float*)std::calloc(ch * dkpas::MAX_BLOCK, sizeof(float));
    if (!e->master_buf || !e->input_buf) {
        if (e->master_buf) std::free(e->master_buf);
        if (e->input_buf) std::free(e->input_buf);
        delete e; return nullptr;
    }
    e->reclaimer = new std::thread(reclaimer_loop, e);
    return (dkpas_engine_t*)e;
}

DKPAS_API int dkpas_engine_open(dkpas_engine_t* e) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    State s = en->state.load();
    if (s == State::CREATED || s == State::PREPARED) { en->state.store(State::OPEN); return DKPAS_OK; }
    if (s == State::OPEN) return DKPAS_OK;
    return DKPAS_ERR_STATE;
}

DKPAS_API int dkpas_engine_start(dkpas_engine_t* e) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    State expected = State::OPEN;
    if (en->state.compare_exchange_strong(expected, State::PLAYING)) return DKPAS_OK;
    expected = State::STOPPED;
    if (en->state.compare_exchange_strong(expected, State::PLAYING)) return DKPAS_OK;
    if (en->state.load() == State::PLAYING) return DKPAS_OK;
    return DKPAS_ERR_STATE;
}

DKPAS_API int dkpas_engine_stop(dkpas_engine_t* e) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    State expected = State::PLAYING;
    if (en->state.compare_exchange_strong(expected, State::STOPPED)) { en->null_running.store(false); wait_quiescent(en); return DKPAS_OK; }
    expected = State::RECORDING;
    if (en->state.compare_exchange_strong(expected, State::STOPPED)) { en->null_running.store(false); wait_quiescent(en); return DKPAS_OK; }
    if (en->state.load() == State::STOPPED) { wait_quiescent(en); return DKPAS_OK; }
    return DKPAS_ERR_STATE;
}

DKPAS_API int dkpas_engine_seek(dkpas_engine_t* e, int64_t sample) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (sample < 0) sample = 0;
    State s = en->state.load();
    if (s == State::PLAYING || s == State::RECORDING) {
        // Defer to block boundary (AS4R-03): push a seek command; if the queue is
        // full (saturated), reject with BUSY so the caller retries — never drop.
        if (!en->seek_cmds.push(sample)) return DKPAS_ERR_BUSY;
        return DKPAS_OK;
    }
    // AS6R-02: Stopped/open — wait for any in-flight callback to leave before
    // touching position/graph (quiescence barrier). After this, no callback runs
    // until start() re-enables PLAYING, so the immediate seek is race-free.
    wait_quiescent(en);
    en->position.store(sample, std::memory_order_release);
    CompiledGraphV2* g = en->active.load(std::memory_order_acquire);
    if (g && g->valid) { g->reset_runtime_state(); g->reposition(sample); }
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_reset(dkpas_engine_t* e) {
    if (!e) return DKPAS_ERR_INVALID;
    return dkpas_engine_seek(e, 0);
}

// AS6R-02/6B: the render core, shared by the RT callback (dkpas_engine_process)
// and offline render (dkpas_engine_process_offline). Sets the cb_active quiescence
// barrier, drains pending swap/seek at the block boundary, renders, meters, and
// publishes metrics. Called only after state + format validation.
static int render_block(Engine* en, const float* in, float* out, uint32_t frames,
                        uint32_t n_events, const void* events, bool offline = false) {
    uint16_t ch = en->channels;
    CbActiveGuard active_guard(en->cb_active);        // AS6R-02 quiescence barrier
    RTInstrument::Guard guard(RTInstrument::instance(), false);
    auto t0 = std::chrono::steady_clock::now();

    CompiledGraphV2* g = apply_pending_swap(en);
    apply_seek_cmds(en);
    g = en->active.load(std::memory_order_acquire);

    if (!g || !g->valid) {
        if (out) std::memset(out, 0, (size_t)ch * frames * sizeof(float));
        return DKPAS_ERR_STATE;
    }
    if (g->channels != ch || g->sample_rate != en->sample_rate) {  // AS6R-01 fail-safe
        if (out) std::memset(out, 0, (size_t)ch * frames * sizeof(float));
        return DKPAS_ERR_STATE;
    }
    {   // D4/R1: live parameters for the active graph (bounded per block; no allocation, no lock). Validated on
        // the control thread against a prototype of the node's processor; a node missing from this graph (stale
        // revision) or a structural parameter is counted as dropped, never applied to the wrong node.
        Engine::ParamMsg m;
        for (uint32_t k = 0; k < 256 && en->params.pop(m); ++k) {
            int32_t i = g->find_key(m.key);
            dkpas::Processor* p = i >= 0 ? g->nodes[i].proc.get() : nullptr;
            if (m.param < 0) {                                       // touch/latch: -1-param = release, -100-param = hold
                if (p) for (auto& l : g->nodes[i].lanes)
                    if ((int32_t)l.param == (m.param <= -100 ? -100 - m.param : -1 - m.param))
                        l.overridden.store(m.param <= -100, std::memory_order_relaxed);
            } else if (!p || p->structural((uint32_t)m.param) || !p->param_ok((uint32_t)m.param, m.value)) {
                en->param_dropped.fetch_add(1, std::memory_order_relaxed);
            } else {
                p->set_param((uint32_t)m.param, m.value);
            }
            en->param_applied_seq.store(m.seq, std::memory_order_release);
        }
    }
    if (in) {
        std::memcpy(en->input_buf, in, (size_t)ch * frames * sizeof(float));
        en->frames_in.fetch_add(frames, std::memory_order_relaxed);
        // AS6-06: streaming capture — push interleaved input to the bounded SPSC
        // ring. Overflow counts dropped samples (never fabricates silence).
        if (en->capture && en->capture->active.load(std::memory_order_acquire)) {
            const float* pin = en->input_buf;
            uint32_t total = (uint32_t)ch * frames;
            // D6 (AS8R-06): a block is pushed whole or dropped whole. The supplier pushed sample by sample, so an
            // overflow in the middle of a block dropped part of a frame and shifted L/R for the rest of the file.
            // The consumer only frees space, so the producer-side free estimate is conservative.
            auto& ring = en->capture->ring;
            if (CaptureState::CAP - 1 - ring.size_approx() >= total) {
                for (uint32_t i = 0; i < total; ++i) ring.push(pin[i]);
                int64_t expected = -1;
                en->capture->start_frame.compare_exchange_strong(
                    expected, en->position.load(std::memory_order_acquire), std::memory_order_acq_rel);
            } else {
                en->capture->dropped.fetch_add(total, std::memory_order_relaxed);
            }
        }
    }
    g->input_channels = ch;
    g->playing = en->playing_flag.load(std::memory_order_relaxed);
    g->offline = offline;
    apply_live_midi(en, g, frames, n_events, events);  // AS4R-07
    {   // R1-ENG: transport loop — split the block at the loop end, soft reposition (tails continue, held notes
        // released by the instruments), so playback and offline render wrap at the same sample.
        uint32_t done = 0;
        while (done < frames) {
            int64_t pos = en->position.load(std::memory_order_acquire);
            uint32_t n = frames - done;
            const bool lp = en->loop_on.load(std::memory_order_acquire);
            const int64_t ls = en->loop_start.load(std::memory_order_relaxed), le = en->loop_end.load(std::memory_order_relaxed);
            if (lp && le > ls && pos < le && pos + n > le) n = (uint32_t)(le - pos);
            g->input_ptr = in ? en->input_buf + (size_t)done * ch : nullptr;   // AS6R-05/6D: input to Input nodes
            g->live_rt = &en->live;                                         // R1-E: session state and commands
            dkpas::live_sync(*g, en->live, en->generation.load(std::memory_order_relaxed), pos);
            g->process_block(pos, n, en->master_buf + (size_t)done * ch);
            dkpas::live_end(en->live, pos + n);
            done += n;
            if (lp && le > ls && pos + n == le) {
                en->position.store(ls, std::memory_order_release);
                g->reposition(ls);
                en->loop_wraps.fetch_add(1, std::memory_order_relaxed);
            } else {
                en->position.fetch_add(n, std::memory_order_release);
            }
        }
    }
    en->frames_out.fetch_add(frames, std::memory_order_relaxed);
    if (out) std::memcpy(out, en->master_buf, (size_t)ch * frames * sizeof(float));

    {   // AS6R-06/6B: C++-side metering (rms) for GUI polling.
        double sl = 0, sr = 0;
        for (uint32_t i = 0; i < frames; ++i) {
            float l = en->master_buf[i * ch];
            float r = (ch >= 2) ? en->master_buf[i * ch + 1] : l;
            sl += (double)l * l; sr += (double)r * r;
        }
        en->last_rms_l.store((float)std::sqrt(sl / std::max(1u, frames)), std::memory_order_relaxed);
        en->last_rms_r.store((float)std::sqrt(sr / std::max(1u, frames)), std::memory_order_relaxed);
    }

    auto t1 = std::chrono::steady_clock::now();
    double us = std::chrono::duration<double, std::micro>(t1 - t0).count();
    en->cb_us.push(us);                                // SPSC publish (AS6R-04)
    en->callbacks.fetch_add(1, std::memory_order_relaxed);
    double deadline = ((double)frames / en->sample_rate) * 1e6;
    if (us > deadline) en->deadline_misses.fetch_add(1, std::memory_order_relaxed);
    return DKPAS_OK;
}

// RT transport callback (device-driven). After Stop -> silence + STATE (AS6R-02).
DKPAS_API int dkpas_engine_process(dkpas_engine_t* e, const float* in, float* out, uint32_t frames,
                         uint32_t n_events, const void* events) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (frames == 0) return DKPAS_OK;
    if (frames > dkpas::MAX_BLOCK) return DKPAS_ERR_INVALID;
    State s = en->state.load();
    if (s == State::CLOSED) return DKPAS_ERR_STATE;
    uint16_t ch = en->channels;
    if (s == State::STOPPED) {                          // AS6R-02: callback after Stop
        if (out) std::memset(out, 0, (size_t)ch * frames * sizeof(float));
        return DKPAS_ERR_STATE;
    }
    return render_block(en, in, out, frames, n_events, events);
}

// AS6R-02/6B: OFFLINE render entry — used by capture_audio/render/explicit control-
// thread calls. Works in STOPPED (the device transport is stopped and quiescent, so
// this is the single producer). NOT used by the device callback. CLOSED -> STATE.
DKPAS_API int dkpas_engine_process_offline(dkpas_engine_t* e, const float* in, float* out, uint32_t frames,
                                 uint32_t n_events, const void* events) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (frames == 0) return DKPAS_OK;
    if (frames > dkpas::MAX_BLOCK) return DKPAS_ERR_INVALID;
    if (en->state.load() == State::CLOSED) return DKPAS_ERR_STATE;
    return render_block(en, in, out, frames, n_events, events, true);
}

DKPAS_API int dkpas_engine_set_graph(dkpas_engine_t* e, dkpas_graph_t* g) {
    // AS4R-02/AS6R-01: bounded SPSC pending queue; ownership transfers on success.
    // The graph's sample_rate and channels MUST match the engine (process writes
    // frames*channels into a master_buf sized by engine.channels — a mismatch is
    // an out-of-bounds write). On any rejection the graph stays with the caller.
    if (!e || !g) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    State s = en->state.load();
    if (s == State::CLOSED) return DKPAS_ERR_STATE;
    if (!dkpas::graph_live(g)) return DKPAS_ERR_STATE;   // AS8R-01: freed or foreign handle
    auto* gr = (CompiledGraphV2*)g;
    if (!gr->valid) return DKPAS_ERR_INVALID;          // only prepared graphs accepted
    if (gr->engine_owned.load()) return DKPAS_ERR_INVALID;  // already transferred — reject
    if (gr->sample_rate != en->sample_rate) return DKPAS_ERR_INVALID;  // AS6R-01 rate mismatch
    if (gr->channels != en->channels) return DKPAS_ERR_INVALID;        // AS6R-01 channel mismatch
    if (gr->block_size == 0 || gr->block_size > dkpas::MAX_BLOCK) return DKPAS_ERR_INVALID;
    // R1: parameter validators for this graph (built before ownership moves; the graph is not yet shared)
    std::unordered_map<uint64_t, std::unique_ptr<dkpas::Processor>> vals;
    for (const auto& nd : gr->nodes) {
        auto proto = dkpas::make_processor(nd.type.c_str(), gr->sample_rate, gr->channels);
        auto* src = dynamic_cast<dkpas::PluginHostLink*>(nd.proc.get());
        auto* dst = dynamic_cast<dkpas::PluginHostLink*>(proto.get());
        if (src && dst) src->clone_mapping(dst);          // plugin parameter slots validate like the node
        if (proto) vals.emplace(nd.key, std::move(proto));
    }
    bool expected = false;
    if (!gr->engine_owned.compare_exchange_strong(expected, true)) return DKPAS_ERR_INVALID;
    if (!en->pending.push(gr)) {
        gr->engine_owned.store(false, std::memory_order_release);
        return DKPAS_ERR_BUSY;
    }
    {
        std::lock_guard<std::mutex> lk(en->param_mu);
        en->validators.swap(vals);
    }
    return DKPAS_OK;
}

// AS8R-01 (DKP OS): device <-> engine binding (internal, same library). A device registers itself on
// open with a detach function; shutdown calls it (stop callbacks, clear the device's engine pointer)
// before anything is freed. device_close unregisters a device that is still bound.
extern "C" void dkpas_engine_internal_attach_device(dkpas_engine_t* e, void* dev, void (*detach)(void*)) {
    if (!e || !dev || !detach) return;
    Engine* en = (Engine*)e;
    std::lock_guard<std::mutex> lk(en->dev_mu);
    en->devices.emplace_back(dev, detach);
}

extern "C" void dkpas_engine_internal_detach_device(dkpas_engine_t* e, void* dev) {
    if (!e || !dev) return;
    Engine* en = (Engine*)e;
    std::lock_guard<std::mutex> lk(en->dev_mu);
    for (size_t i = 0; i < en->devices.size(); ++i)
        if (en->devices[i].first == dev) { en->devices.erase(en->devices.begin() + (long)i); break; }
}

DKPAS_API void dkpas_engine_shutdown(dkpas_engine_t* e) {
    if (!e) return;
    Engine* en = (Engine*)e;
    // AS8R-01 (DKP OS) teardown order: (0) stop + detach bound devices — no device callback after this;
    // (1) stop the internal null producer; (2) quiescence; (3) stop capture (writer drained, file
    // finalized) while the engine is still intact; (4) CLOSED, stop the reclaimer, destroy every graph
    // exactly once (pointers cleared); (5) free buffers.
    std::vector<std::pair<void*, void (*)(void*)>> devs;
    {
        std::lock_guard<std::mutex> lk(en->dev_mu);
        devs.swap(en->devices);
    }
    for (auto& d : devs) d.second(d.first);
    en->null_running.store(false);
    if (en->null_thread) { en->null_thread->join(); delete en->null_thread; en->null_thread = nullptr; }
    wait_quiescent(en);
    if (en->capture) {
        if (en->capture->active.load()) dkpas_engine_stop_capture(e);
        if (en->capture->fp) { std::fclose(en->capture->fp); en->capture->fp = nullptr; }
        delete en->capture; en->capture = nullptr;
    }
    en->state.store(State::CLOSED);
    en->reclaim_running.store(false, std::memory_order_release);
    if (en->reclaimer) { en->reclaimer->join(); delete en->reclaimer; en->reclaimer = nullptr; }
    destroy_graph(en->active.exchange(nullptr));
    CompiledGraphV2* p = nullptr;
    while (en->pending.pop(p)) destroy_graph(p);
    destroy_graph(en->deferred_retire.exchange(nullptr));
    if (en->master_buf) std::free(en->master_buf);
    if (en->input_buf) std::free(en->input_buf);
    delete en;
}

DKPAS_API dkpas_graph_t* dkpas_graph_create(uint32_t sr, uint16_t ch) {
    if (sr == 0 || sr > 768000 || ch == 0 || ch > 8) return nullptr;
    auto* g = new (std::nothrow) CompiledGraphV2();
    if (!g) return nullptr;
    g->sample_rate = sr; g->channels = ch;
    dkpas::g_graphs_live.fetch_add(1, std::memory_order_relaxed);
    dkpas::graph_register(g);
    return (dkpas_graph_t*)g;
}

// Control-thread access to a graph the caller still owns (not transferred, registered).
// Any change through it un-prepares the graph (prepare again before set_graph/render).
static CompiledGraphV2* owned_graph(dkpas_graph_t* g) {
    if (!g || !dkpas::graph_live(g)) return nullptr;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return nullptr;
    gr->valid = false;
    return gr;
}

static int add_proc(CompiledGraphV2* gr, const char* id, const char* type, const char* in_bus, const char* out_bus,
                    std::unique_ptr<dkpas::Processor> p) {
    if (!gr || !id || !id[0]) return DKPAS_ERR_INVALID;
    gr->valid = false;                                           // structure changed: prepare again before use
    return gr->add_node(id, type, in_bus, out_bus, std::move(p)) >= 0 ? DKPAS_OK : DKPAS_ERR_INVALID;
}

static bool bus_name_ok(const char* b) { return !b || std::strlen(b) <= 200; }

// ---- generic graph construction (R1-ENG) ----
DKPAS_API int dkpas_graph_add_node(dkpas_graph_t* g, const char* id, const char* type, const char* in_bus,
                                   const char* out_bus) {
    auto* gr = owned_graph(g);
    if (!gr || !type || !bus_name_ok(in_bus) || !bus_name_ok(out_bus)) return gr ? DKPAS_ERR_INVALID : DKPAS_ERR_STATE;
    auto p = dkpas::make_processor(type, gr->sample_rate, gr->channels);
    if (!p) return DKPAS_ERR_UNSUPPORTED;
    return add_proc(gr, id, type, in_bus, out_bus, std::move(p));
}

DKPAS_API int dkpas_graph_set_sidechain(dkpas_graph_t* g, const char* node_id, const char* sc_bus) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    int32_t i = gr->find(node_id);
    if (i < 0 || !bus_name_ok(sc_bus)) return DKPAS_ERR_INVALID;
    gr->nodes[i].sc_name = sc_bus ? sc_bus : "";
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_add_aux_out(dkpas_graph_t* g, const char* node_id, const char* bus) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    int32_t i = gr->find(node_id);
    if (i < 0 || !bus || !bus[0] || !bus_name_ok(bus)) return DKPAS_ERR_INVALID;
    if (gr->nodes[i].aux_names.size() >= dkpas::MAX_AUX_OUT) return DKPAS_ERR_OVERFLOW;
    gr->nodes[i].aux_names.emplace_back(bus);
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_node_param(dkpas_graph_t* g, const char* node_id, uint32_t param, float value) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    int32_t i = gr->find(node_id);
    if (i < 0) return DKPAS_ERR_INVALID;
    if (!gr->nodes[i].proc->param_ok(param, value)) return DKPAS_ERR_INVALID;
    gr->nodes[i].proc->set_param(param, value);
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_add_clip(dkpas_graph_t* g, const char* node_id, uint64_t asset, int64_t position,
                                   uint64_t src_offset, uint64_t length, float gain, float pan, uint64_t fade_in,
                                   uint64_t fade_out, int reverse) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    int32_t i = gr->find(node_id);
    if (i < 0) return DKPAS_ERR_INVALID;
    auto* host = dynamic_cast<dkpas::ClipHost*>(gr->nodes[i].proc.get());
    if (!host) return DKPAS_ERR_INVALID;
    dkpas::AssetRef a = dkpas::asset_lookup(asset);
    if (!a) return DKPAS_ERR_INVALID;
    if (a->sample_rate != gr->sample_rate) return DKPAS_ERR_UNSUPPORTED;   // resample on import, never silently
    return host->add_clip(std::move(a), position, src_offset, length, gain, pan, fade_in, fade_out, reverse != 0)
               ? DKPAS_OK : DKPAS_ERR_INVALID;
}

DKPAS_API int dkpas_graph_set_sample(dkpas_graph_t* g, const char* node_id, uint32_t slot, uint64_t asset,
                                     uint8_t root, uint8_t lo_key, uint8_t hi_key, uint8_t lo_vel, uint8_t hi_vel) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    int32_t i = gr->find(node_id);
    if (i < 0) return DKPAS_ERR_INVALID;
    auto* host = dynamic_cast<dkpas::SampleHost*>(gr->nodes[i].proc.get());
    if (!host) return DKPAS_ERR_INVALID;
    dkpas::AssetRef a = dkpas::asset_lookup(asset);
    if (!a) return DKPAS_ERR_INVALID;
    return host->set_sample(slot, std::move(a), root, lo_key, hi_key, lo_vel, hi_vel) ? DKPAS_OK : DKPAS_ERR_INVALID;
}

DKPAS_API int dkpas_graph_add_automation(dkpas_graph_t* g, const char* node_id, uint32_t param, uint32_t n,
                                         const int64_t* pos, const float* values, const uint8_t* shapes) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    int32_t i = gr->find(node_id);
    if (i < 0 || n == 0 || !pos || !values || param >= dkpas::MAX_PARAMS) return DKPAS_ERR_INVALID;
    if (n > dkpas::MAX_MIDI_EVENTS) return DKPAS_ERR_OVERFLOW;
    dkpas::Node& nd = gr->nodes[i];
    for (auto& l : nd.lanes) if (l.param == param) return DKPAS_ERR_INVALID;   // one lane per parameter
    dkpas::AutoLane lane;
    lane.param = param;
    lane.pts.reserve(n);
    for (uint32_t k = 0; k < n; ++k) {
        const uint8_t sh = shapes ? shapes[k] : dkpas::AUTO_LINEAR;
        if (pos[k] < 0 || (k > 0 && pos[k] < pos[k - 1]) || sh > dkpas::AUTO_LINEAR_DB) return DKPAS_ERR_INVALID;
        if (!nd.proc->param_ok(param, values[k])) return DKPAS_ERR_INVALID;
        lane.pts.push_back({pos[k], values[k], sh});
    }
    nd.lanes.push_back(std::move(lane));
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_set_tempo(dkpas_graph_t* g, uint32_t n, const int64_t* samples, const double* bpm,
                                    const uint8_t* num, const uint8_t* den) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    if (n == 0 || n > 100000 || !samples || !bpm || !num || !den || samples[0] != 0) return DKPAS_ERR_INVALID;
    std::vector<dkpas::TempoSeg> segs;
    double beat = 0.0, bar_beat = 0.0;
    for (uint32_t k = 0; k < n; ++k) {
        if (!(bpm[k] >= 1.0 && bpm[k] <= 999.0) || num[k] == 0 || num[k] > 32 ||
            !(den[k] == 1 || den[k] == 2 || den[k] == 4 || den[k] == 8 || den[k] == 16 || den[k] == 32))
            return DKPAS_ERR_INVALID;
        if (k > 0) {
            if (samples[k] <= samples[k - 1]) return DKPAS_ERR_INVALID;
            const auto& p = segs.back();
            beat = p.beat + (double)(samples[k] - p.sample) * p.bpm / (60.0 * gr->sample_rate);
            // a signature change starts a new bar at the next bar line of the previous signature (or here if on one)
            const double bpb = p.num * 4.0 / p.den;
            const double bars = std::ceil((beat - p.bar_beat) / bpb - 1e-9);
            bar_beat = (num[k] != p.num || den[k] != p.den) ? p.bar_beat + bars * bpb : p.bar_beat;
            if (bar_beat > beat + 1e-9 && (num[k] != p.num || den[k] != p.den)) bar_beat = beat;
        }
        segs.push_back({samples[k], beat, bpm[k], num[k], den[k], bar_beat});
    }
    gr->tempo.segs = std::move(segs);
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_get_latency(dkpas_graph_t* g, uint32_t* total) {
    if (!g || !total || !dkpas::graph_live(g)) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load() || !gr->valid) return DKPAS_ERR_STATE;
    *total = gr->total_latency;
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_node_info(dkpas_graph_t* g, const char* node_id, uint32_t* latency, uint32_t* pdc,
                                    uint32_t* in_lat, uint32_t* tail) {
    if (!g || !dkpas::graph_live(g)) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load() || !gr->valid) return DKPAS_ERR_STATE;
    int32_t i = gr->find(node_id);
    if (i < 0) return DKPAS_ERR_INVALID;
    const auto& nd = gr->nodes[i];
    if (latency) *latency = nd.proc->latency();
    if (pdc) *pdc = nd.pdc;
    if (in_lat) *in_lat = nd.in_lat;
    if (tail) *tail = nd.proc->tail();
    return DKPAS_OK;
}

// R1-D: connect a "plugin" node to a running plugin host (its stream file) and map parameter slots.
DKPAS_API int dkpas_graph_plugin_attach(dkpas_graph_t* g, const char* node_id, const char* path) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    int32_t i = gr->find(node_id);
    if (i < 0 || !path) return DKPAS_ERR_INVALID;
    auto* link = dynamic_cast<dkpas::PluginHostLink*>(gr->nodes[i].proc.get());
    if (!link) return DKPAS_ERR_INVALID;
    std::string err;
    if (!link->attach(path, err)) { std::snprintf(gr->error, sizeof(gr->error), "%s", err.c_str()); return DKPAS_ERR_DEVICE; }
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_plugin_map_param(dkpas_graph_t* g, const char* node_id, uint32_t slot, uint32_t plugin_param,
                                           double lo, double hi) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    int32_t i = gr->find(node_id);
    if (i < 0) return DKPAS_ERR_INVALID;
    auto* link = dynamic_cast<dkpas::PluginHostLink*>(gr->nodes[i].proc.get());
    return link && link->map_param(slot, plugin_param, lo, hi) ? DKPAS_OK : DKPAS_ERR_INVALID;
}

DKPAS_API int dkpas_engine_get_plugin_stats(dkpas_engine_t* e, const char* node_id, uint64_t* misses, uint64_t* chunks) {
    if (!e || !node_id) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    std::lock_guard<std::mutex> lk(en->meter_mu);
    CompiledGraphV2* g = en->active.load(std::memory_order_acquire);
    if (!g || !g->valid) return DKPAS_ERR_STATE;
    int32_t i = g->find_key(dkpas::node_key(node_id));
    if (i < 0) return DKPAS_ERR_INVALID;
    auto* link = dynamic_cast<dkpas::PluginHostLink*>(g->nodes[i].proc.get());
    return link && link->stats(misses, chunks) ? DKPAS_OK : DKPAS_ERR_INVALID;
}

DKPAS_API const char* dkpas_graph_error(dkpas_graph_t* g) {
    if (!g || !dkpas::graph_live(g)) return "invalid graph handle";
    return ((CompiledGraphV2*)g)->error;
}

// ---- legacy constructors (v0.6 ABI), implemented with v3 processors ----
DKPAS_API int dkpas_graph_add_oscillator(dkpas_graph_t* g, const char* id, double freq, int wt, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    if (freq < 0 || freq > 20000.0) return DKPAS_ERR_INVALID;
    if (wt < 0 || wt > 3) return DKPAS_ERR_INVALID;
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    return add_proc(gr, id, "osc", "", out_bus, dkpas::make_osc(freq, wt, gr->sample_rate));
}

DKPAS_API int dkpas_graph_add_input(dkpas_graph_t* g, const char* id, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    return add_proc(gr, id, "input", "", out_bus, dkpas::make_processor("input", gr->sample_rate, gr->channels));
}

DKPAS_API int dkpas_graph_add_gain(dkpas_graph_t* g, const char* id, float gain_db, float pan, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    if (!std::isfinite(gain_db) || gain_db > 24.0f || pan < -1.0f || pan > 1.0f) return DKPAS_ERR_INVALID;
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    auto p = dkpas::make_processor("gain", gr->sample_rate, gr->channels);
    p->set_param(DKPAS_P_GAIN, std::pow(10.0f, gain_db / 20.0f));
    p->set_param(DKPAS_P_PAN, pan);
    p->reset();
    return add_proc(gr, id, "gain", "", out_bus, std::move(p));
}

// legacy live parameter validation (gain nodes): the v0.6 ids are the strip ids 0..2
static bool param_value_ok(int param, float value) {
    if (!std::isfinite(value)) return false;
    if (param == DKPAS_PARAM_GAIN_LINEAR) return value >= 0.0f && value <= 16.0f;
    if (param == DKPAS_PARAM_PAN) return value >= -1.0f && value <= 1.0f;
    if (param == DKPAS_PARAM_PAN_LAW_ALWAYS) return value == 0.0f || value == 1.0f;
    return false;
}

DKPAS_API int dkpas_graph_set_param(dkpas_graph_t* g, const char* node_id, int param, float value) {
    if (!g || !node_id || !param_value_ok(param, value)) return DKPAS_ERR_INVALID;
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    int32_t i = gr->find(node_id);
    if (i < 0 || (gr->nodes[i].type != "gain" && gr->nodes[i].type != "strip" && gr->nodes[i].type != "send"))
        return DKPAS_ERR_INVALID;
    gr->nodes[i].proc->set_param((uint32_t)param, value);
    gr->nodes[i].proc->reset();          // initial value: no ramp from the default
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_add_delay(dkpas_graph_t* g, const char* id, uint32_t delay_samples, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    if (delay_samples > dkpas::MAX_BLOCK) return DKPAS_ERR_INVALID;   // bounded
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    return add_proc(gr, id, "delay", "", out_bus, dkpas::make_delay_node(delay_samples, false));
}

DKPAS_API int dkpas_graph_add_latency_node(dkpas_graph_t* g, const char* id, uint32_t latency, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    if (latency > dkpas::MAX_LATENCY) return DKPAS_ERR_INVALID;
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    return add_proc(gr, id, "latency", "", out_bus, dkpas::make_delay_node(latency, true));
}

DKPAS_API int dkpas_graph_set_in_bus(dkpas_graph_t* g, const char* node_id, const char* in_bus) {
    if (!g || !node_id) return DKPAS_ERR_INVALID;
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    int32_t i = gr->find(node_id);
    if (i < 0 || !bus_name_ok(in_bus)) return DKPAS_ERR_INVALID;
    gr->nodes[i].in_name = in_bus ? in_bus : "";
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_add_midi_instrument(dkpas_graph_t* g, const char* id, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    return add_proc(gr, id, "sine_inst", "", out_bus, dkpas::make_processor("sine_inst", gr->sample_rate, gr->channels));
}

DKPAS_API int dkpas_graph_add_audio_clip(dkpas_graph_t* g, const char* id, const float* data, uint32_t channels,
                                         uint32_t frames, uint32_t start, uint32_t length, const char* out_bus) {
    if (!g || !id || !data) return DKPAS_ERR_INVALID;
    if (channels == 0 || channels > 8 || frames == 0) return DKPAS_ERR_INVALID;
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    uint64_t h = 0;
    int rc = dkpas_asset_create(data, channels, frames, gr->sample_rate, &h);
    if (rc != DKPAS_OK) return rc;
    rc = add_proc(gr, id, "clips", "", out_bus, dkpas::make_processor("clips", gr->sample_rate, gr->channels));
    if (rc == DKPAS_OK) {
        uint64_t len = std::min<uint64_t>(length, frames);
        if (len > 0) rc = dkpas_graph_add_clip(g, id, h, start, 0, len, 1.0f, 0.0f, 0, 0, 0);
    }
    dkpas_asset_release(h);   // the clip (if any) keeps its own reference
    return rc;
}

// AS4R-06: full validation of all pointer/length/kind/channel/value inputs; typed rejection (OVERFLOW) instead of
// silent truncation. Kinds: 0 NoteOff, 1 NoteOn, 2 CC, 3 PitchBend (d1 LSB, d2 MSB), 4 Program, 5 ChannelPressure,
// 6 PolyPressure. Replaces the node's schedule; order is stable by sample with note-offs first at equal samples.
static int set_schedule(dkpas_graph_t* g, const char* node_id, const int64_t* samples, const uint8_t* kinds,
                        const uint8_t* ch_, const uint8_t* d1, const uint8_t* d2, uint32_t n) {
    if (!g || !node_id) return DKPAS_ERR_INVALID;
    if (n == 0) return DKPAS_OK;
    if (!samples || !kinds || !ch_ || !d1 || !d2) return DKPAS_ERR_INVALID;
    if (n > dkpas::MAX_MIDI_EVENTS) return DKPAS_ERR_OVERFLOW;
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    for (uint32_t k = 0; k < n; ++k) {
        if (samples[k] < 0 || kinds[k] > dkpas::MIDI_KIND_MAX || ch_[k] > 15 || d1[k] > 127 || d2[k] > 127)
            return DKPAS_ERR_INVALID;
    }
    int32_t i = gr->find(node_id);
    if (i < 0 || !gr->nodes[i].proc->wants_midi()) return DKPAS_ERR_INVALID;
    auto& sched = gr->nodes[i].schedule;
    sched.clear();
    sched.reserve(n);
    for (uint32_t k = 0; k < n; ++k) {
        dkpas::MidiEvent ev; ev.sample = samples[k]; ev.kind = (dkpas::MidiKind)kinds[k];
        ev.channel = ch_[k]; ev.data1 = d1[k]; ev.data2 = d2[k];
        sched.push_back({samples[k], ev});
    }
    std::stable_sort(sched.begin(), sched.end(), [](const dkpas::ScheduledMidi& a, const dkpas::ScheduledMidi& b) {
        if (a.sample != b.sample) return a.sample < b.sample;
        return (a.ev.kind == dkpas::MidiKind::NoteOff ? 0 : 1) < (b.ev.kind == dkpas::MidiKind::NoteOff ? 0 : 1);
    });
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_add_midi(dkpas_graph_t* g, const char* node_id, const uint32_t* samples,
                                   const uint8_t* kinds, const uint8_t* ch_, const uint8_t* d1,
                                   const uint8_t* d2, uint32_t n) {
    if (n > 0 && !samples) return DKPAS_ERR_INVALID;
    if (n > dkpas::MAX_MIDI_EVENTS) return DKPAS_ERR_OVERFLOW;
    std::vector<int64_t> s64(samples ? samples : (const uint32_t*)nullptr, samples ? samples + n : (const uint32_t*)nullptr);
    return set_schedule(g, node_id, n ? s64.data() : nullptr, kinds, ch_, d1, d2, n);
}

// 64-bit positions for long sessions (beyond 2^32 samples).
DKPAS_API int dkpas_graph_add_midi64(dkpas_graph_t* g, const char* node_id, const int64_t* samples,
                                     const uint8_t* kinds, const uint8_t* ch_, const uint8_t* d1,
                                     const uint8_t* d2, uint32_t n) {
    return set_schedule(g, node_id, samples, kinds, ch_, d1, d2, n);
}

DKPAS_API int dkpas_graph_prepare(dkpas_graph_t* g) {
    if (!g) return DKPAS_ERR_INVALID;
    if (!dkpas::graph_live(g)) return DKPAS_ERR_STATE;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;   // cannot re-prepare a transferred graph
    if (gr->valid) return DKPAS_OK;
    return gr->prepare() ? DKPAS_OK : DKPAS_ERR_INVALID;
}

DKPAS_API void dkpas_graph_destroy(dkpas_graph_t* g) {
    // AS4R-02: if the graph was transferred to an engine (set_graph succeeded),
    // the caller's handle is invalidated — refuse to avoid double-free.
    if (!g) return;
    auto* gr = (CompiledGraphV2*)g;
    {
        // AS8R-01 (DKP OS): check and unregister under one lock — a freed or foreign handle is never
        // dereferenced, a transferred graph stays with the engine.
        std::lock_guard<std::mutex> lk(dkpas::g_graph_mu);
        if (!dkpas::graph_registry().count(g)) return;
        if (gr->engine_owned.load()) return;
        dkpas::graph_registry().erase(g);
    }
    dkpas::free_graph(gr);
}

// AS8R-01 test hook: is the handle a live (not yet freed) graph?
DKPAS_API int dkpas_graph_test_is_live(const dkpas_graph_t* g) {
    return dkpas::graph_live(g) ? 1 : 0;
}

DKPAS_API int dkpas_engine_set_param(dkpas_engine_t* e, const char* node_id, int param, float value,
                                     uint64_t* seq_out) {
    if (!e || !node_id || !param_value_ok(param, value) || param == DKPAS_PARAM_PAN_LAW_ALWAYS)
        return DKPAS_ERR_INVALID;            // the law is part of the graph, not a live parameter
    Engine* en = (Engine*)e;
    if (en->state.load() == State::CLOSED) return DKPAS_ERR_STATE;
    std::lock_guard<std::mutex> lk(en->param_mu);          // control plane only
    Engine::ParamMsg m{dkpas::node_key(node_id), en->param_next_seq + 1, param, value};
    if (!en->params.push(m)) return DKPAS_ERR_BUSY;
    en->param_next_seq = m.seq;
    if (seq_out) *seq_out = m.seq;
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_get_param_ack(dkpas_engine_t* e, uint64_t* applied_seq, uint64_t* dropped) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (applied_seq) *applied_seq = en->param_applied_seq.load(std::memory_order_acquire);
    if (dropped) *dropped = en->param_dropped.load(std::memory_order_relaxed);
    return DKPAS_OK;
}

// R1-ENG: live parameter of any node (validated against a prototype of its processor; applied at the next block
// boundary with the processor's own smoothing). The returned seq is acknowledged through get_param_ack.
DKPAS_API int dkpas_engine_set_node_param(dkpas_engine_t* e, const char* node_id, uint32_t param, float value,
                                          uint64_t* seq_out) {
    if (!e || !node_id || param >= dkpas::MAX_PARAMS || !std::isfinite(value)) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (en->state.load() == State::CLOSED) return DKPAS_ERR_STATE;
    const uint64_t key = dkpas::node_key(node_id);
    std::lock_guard<std::mutex> lk(en->param_mu);
    auto it = en->validators.find(key);
    if (it == en->validators.end()) return DKPAS_ERR_INVALID;               // no such node in the current graph
    if (it->second->structural(param)) return DKPAS_ERR_UNSUPPORTED;        // needs a graph rebuild
    if (!it->second->param_ok(param, value)) return DKPAS_ERR_INVALID;
    Engine::ParamMsg m{key, en->param_next_seq + 1, (int32_t)param, value};
    if (!en->params.push(m)) return DKPAS_ERR_BUSY;
    en->param_next_seq = m.seq;
    if (seq_out) *seq_out = m.seq;
    return DKPAS_OK;
}

// R1-ENG: automation touch/latch — hold=1 makes the manual value override the lane, hold=0 returns to the lane.
DKPAS_API int dkpas_engine_touch(dkpas_engine_t* e, const char* node_id, uint32_t param, int hold, uint64_t* seq_out) {
    if (!e || !node_id || param >= dkpas::MAX_PARAMS) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (en->state.load() == State::CLOSED) return DKPAS_ERR_STATE;
    std::lock_guard<std::mutex> lk(en->param_mu);
    Engine::ParamMsg m{dkpas::node_key(node_id), en->param_next_seq + 1,
                       hold ? -100 - (int32_t)param : -1 - (int32_t)param, 0.0f};
    if (!en->params.push(m)) return DKPAS_ERR_BUSY;
    en->param_next_seq = m.seq;
    if (seq_out) *seq_out = m.seq;
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_set_loop(dkpas_engine_t* e, int64_t start, int64_t end, int enabled) {
    if (!e) return DKPAS_ERR_INVALID;
    if (enabled && (start < 0 || end <= start)) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    en->loop_on.store(false, std::memory_order_release);
    en->loop_start.store(start, std::memory_order_relaxed);
    en->loop_end.store(end, std::memory_order_relaxed);
    en->loop_on.store(enabled != 0, std::memory_order_release);
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_get_loop_wraps(dkpas_engine_t* e, uint64_t* wraps) {
    if (!e || !wraps) return DKPAS_ERR_INVALID;
    *wraps = ((Engine*)e)->loop_wraps.load();
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_set_playing(dkpas_engine_t* e, int playing) {
    if (!e) return DKPAS_ERR_INVALID;
    ((Engine*)e)->playing_flag.store(playing != 0);
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_set_midi_target(dkpas_engine_t* e, const char* node_id) {
    if (!e) return DKPAS_ERR_INVALID;
    ((Engine*)e)->midi_target.store(node_id && node_id[0] ? dkpas::node_key(node_id) : 0);
    return DKPAS_OK;
}

// Live MIDI from the control thread (virtual keyboard, MIDI input devices): applied at the next block start.
DKPAS_API int dkpas_engine_send_midi(dkpas_engine_t* e, const char* node_id, const dkpas_midi_event_t* evs, uint32_t n) {
    if (!e || (n && !evs) || n > 1024) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (en->state.load() == State::CLOSED) return DKPAS_ERR_STATE;
    for (uint32_t k = 0; k < n; ++k)
        if (evs[k].kind > dkpas::MIDI_KIND_MAX || evs[k].channel > 15 || evs[k].data1 > 127 || evs[k].data2 > 127)
            return DKPAS_ERR_INVALID;
    const uint64_t key = node_id && node_id[0] ? dkpas::node_key(node_id) : 0;
    std::lock_guard<std::mutex> lk(en->live_mu);
    for (uint32_t k = 0; k < n; ++k)
        if (!en->live_midi.push(Engine::LiveMidi{key, evs[k]})) return DKPAS_ERR_BUSY;
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_get_midi_dropped(dkpas_engine_t* e, uint64_t* dropped) {
    if (!e || !dropped) return DKPAS_ERR_INVALID;
    *dropped = ((Engine*)e)->midi_dropped.load();
    return DKPAS_OK;
}

// Meter of a node of the active graph: peak L/R, rms L/R of the last block (strip, instruments, effects).
DKPAS_API int dkpas_engine_get_node_meter(dkpas_engine_t* e, const char* node_id, float* out4) {
    if (!e || !node_id || !out4) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    std::lock_guard<std::mutex> lk(en->meter_mu);
    CompiledGraphV2* g = en->active.load(std::memory_order_acquire);
    if (!g || !g->valid) return DKPAS_ERR_STATE;
    int32_t i = g->find_key(dkpas::node_key(node_id));
    if (i < 0) return DKPAS_ERR_INVALID;
    return g->nodes[i].proc->meter(out4) ? DKPAS_OK : DKPAS_ERR_UNSUPPORTED;
}

// R1-F: live loudness meter of the active graph (fx.loudness node)
DKPAS_API int dkpas_engine_get_loudness(dkpas_engine_t* e, const char* node_id, dkpas_loudness_t* out) {
    if (!e || !node_id || !out) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    std::lock_guard<std::mutex> lk(en->meter_mu);
    CompiledGraphV2* g = en->active.load(std::memory_order_acquire);
    if (!g || !g->valid) return DKPAS_ERR_STATE;
    int32_t i = g->find_key(dkpas::node_key(node_id));
    if (i < 0) return DKPAS_ERR_INVALID;
    auto* h = dynamic_cast<dkpas::LoudnessHost*>(g->nodes[i].proc.get());
    if (!h) return DKPAS_ERR_UNSUPPORTED;
    double v[10];
    h->read(v);
    out->momentary = v[0]; out->short_term = v[1]; out->integrated = v[2]; out->lra = v[3];
    out->max_momentary = v[4]; out->max_short_term = v[5]; out->true_peak_dbtp = v[6]; out->sample_peak_dbfs = v[7];
    out->gating_blocks = (uint64_t)v[8]; out->seconds = v[9]; out->running = h->is_running() ? 1 : 0;
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_loudness_control(dkpas_engine_t* e, const char* node_id, int op) {
    if (!e || !node_id || op < 0 || op > 2) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    std::lock_guard<std::mutex> lk(en->meter_mu);
    CompiledGraphV2* g = en->active.load(std::memory_order_acquire);
    if (!g || !g->valid) return DKPAS_ERR_STATE;
    int32_t i = g->find_key(dkpas::node_key(node_id));
    if (i < 0) return DKPAS_ERR_INVALID;
    auto* h = dynamic_cast<dkpas::LoudnessHost*>(g->nodes[i].proc.get());
    if (!h) return DKPAS_ERR_UNSUPPORTED;
    h->control(op);
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_get_latency(dkpas_engine_t* e, uint32_t* total) {
    if (!e || !total) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    std::lock_guard<std::mutex> lk(en->meter_mu);
    CompiledGraphV2* g = en->active.load(std::memory_order_acquire);
    if (!g || !g->valid) return DKPAS_ERR_STATE;
    *total = g->total_latency;
    return DKPAS_OK;
}

// FX-11 analyzer: newest mono samples of a meter node (oldest first) for the spectrum view.
DKPAS_API int dkpas_engine_read_scope(dkpas_engine_t* e, const char* node_id, float* out, uint32_t n, uint32_t* got) {
    if (!e || !node_id || !out || !got) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    std::lock_guard<std::mutex> lk(en->meter_mu);
    CompiledGraphV2* g = en->active.load(std::memory_order_acquire);
    if (!g || !g->valid) return DKPAS_ERR_STATE;
    int32_t i = g->find_key(dkpas::node_key(node_id));
    if (i < 0) return DKPAS_ERR_INVALID;
    dkpas::ScopeRing* r = g->nodes[i].proc->scope_ring();
    if (!r) return DKPAS_ERR_UNSUPPORTED;
    *got = r->read(out, n);
    return DKPAS_OK;
}


DKPAS_API int dkpas_render_wav(dkpas_graph_t* g, const char* path, uint32_t total_frames, uint32_t block_size) {
    // AS4R-05: validate block_size before the loop (0 stalled; >MAX_BLOCK overflowed blk).
    if (!g || !path) return DKPAS_ERR_INVALID;
    if (block_size == 0 || block_size > dkpas::MAX_BLOCK) return DKPAS_ERR_INVALID;
    if (total_frames == 0) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (!gr->valid) return DKPAS_ERR_INVALID;
    dkpas::Buffer master(gr->channels, total_frames);
    master.sample_rate = gr->sample_rate;
    dkpas::RTInstrument::instance().reset();
    RTInstrument::Guard guard(RTInstrument::instance(), false);
    uint32_t pos = 0;
    float blk[dkpas::MAX_BLOCK * 8];
    while (pos < total_frames) {
        uint32_t n = std::min(block_size, total_frames - pos);
        gr->process_block(pos, n, blk);
        for (uint32_t c = 0; c < gr->channels; ++c)
            for (uint32_t i = 0; i < n; ++i)
                master.channel(c)[pos + i] = blk[i * gr->channels + c];
        pos += n;
    }
    return dkpas::write_wav(path, master, 24) ? DKPAS_OK : DKPAS_ERR_INVALID;
}

static void null_backend_thread(Engine* en, uint32_t blocks, bool realtime_pace) {
    uint32_t bs = en->block_size;
    double per_block = (double)bs / en->sample_rate;
    std::vector<float> inbuf(en->channels * bs, 0.0f);
    std::vector<float> outbuf(en->channels * bs, 0.0f);
    auto next_deadline = std::chrono::steady_clock::now();
    for (uint32_t b = 0; b < blocks && en->null_running.load(std::memory_order_acquire); ++b) {
        if (en->synth_mode == 1) {
            for (uint32_t i = 0; i < bs; ++i) {
                float v = 0.5f * (float)std::sin(en->synth_phase);
                en->synth_phase += 2.0 * std::numbers::pi * 440.0 / en->sample_rate;
                for (uint16_t c = 0; c < en->channels; ++c) inbuf[i * en->channels + c] = v;
            }
        }
        dkpas_engine_process((dkpas_engine_t*)en, inbuf.data(), outbuf.data(), bs, 0, nullptr);
        if (realtime_pace) {
            next_deadline += std::chrono::microseconds((int64_t)(per_block * 1e6));
            std::this_thread::sleep_until(next_deadline);
        }
    }
}

DKPAS_API int dkpas_null_backend_run(dkpas_engine_t* e, uint32_t blocks, int realtime_pace) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (en->null_thread) return DKPAS_ERR_STATE;   // already running — single producer
    en->null_running.store(true);
    en->null_thread = new std::thread([en, blocks, realtime_pace]() {
        null_backend_thread(en, blocks, realtime_pace != 0);
    });
    en->null_thread->join();
    delete en->null_thread; en->null_thread = nullptr;
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_set_synth_input(dkpas_engine_t* e, int mode) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    en->synth_mode = mode;
    return DKPAS_OK;
}

// AS6R-05: expose the negotiated format so the device layer configures the
// native callback at the engine's rate/channels/block (no fixed 48000/2/256).
DKPAS_API int dkpas_engine_get_format(dkpas_engine_t* e, uint32_t* sr, uint16_t* ch, uint16_t* bs) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (sr) *sr = en->sample_rate;
    if (ch) *ch = en->channels;
    if (bs) *bs = en->block_size;
    return DKPAS_OK;
}

// AS6R-06/6B: C++-side meter + transport position for GUI polling during
// device-driven Play (no Python transport loop). rms are linear (0..1).
DKPAS_API int dkpas_engine_get_meter(dkpas_engine_t* e, float* rms_l, float* rms_r, int64_t* position) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (rms_l) *rms_l = en->last_rms_l.load(std::memory_order_relaxed);
    if (rms_r) *rms_r = en->last_rms_r.load(std::memory_order_relaxed);
    if (position) *position = en->position.load(std::memory_order_acquire);
    return DKPAS_OK;
}

// AS6-06 streaming capture: arm a capture ring + writer thread. The callback
// pushes interleaved input to the SPSC ring; the writer drains to <path>.tmp
// (atomic rename on stop). Returns DKPAS_OK or typed error.
DKPAS_API int dkpas_engine_start_capture(dkpas_engine_t* e, const char* path) {
    if (!e || !path) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (en->capture && en->capture->active.load()) return DKPAS_ERR_STATE;
    if (!en->capture) en->capture = new (std::nothrow) CaptureState();
    if (!en->capture) return DKPAS_ERR_NOMEM;
    CaptureState* c = en->capture;
    c->sr = en->sample_rate; c->ch = en->channels;
    c->path = path; c->tmp_path = std::string(path) + ".tmp";
    c->dropped.store(0); c->captured.store(0);
    c->start_frame.store(-1); c->data_bytes = 0;
    c->io_error.store(0, std::memory_order_relaxed);
    c->fp = std::fopen(c->tmp_path.c_str(), "wb");
    if (!c->fp) return DKPAS_ERR_INVALID;
    // AS7-10: disable stdio buffering so each fwrite reaches the kernel (and a
    // RLIMIT_FSIZE / ENOSPC short write) immediately. With buffering, fwrites
    // succeed into the stdio buffer and the limit is only hit on flush/close,
    // which would make `captured` overcount samples that never reached disk.
    // Unbuffered writes are fine: the writer is a NON-RT thread (not the
    // callback); correctness of the frame count beats syscall batching here.
    std::setvbuf(c->fp, nullptr, _IONBF, 0);
    // AS7-10: if the header itself cannot be written, fail before recording.
    if (!write_wav_header(c->fp, c->sr, c->ch, 24)) {
        std::fclose(c->fp); c->fp = nullptr;
        std::remove(c->tmp_path.c_str());
        return DKPAS_ERR_DEVICE;
    }
    c->active.store(true, std::memory_order_release);
    c->writer = new (std::nothrow) std::thread(capture_writer, c);
    if (!c->writer) { c->active.store(false); std::fclose(c->fp); c->fp = nullptr; return DKPAS_ERR_NOMEM; }
    return DKPAS_OK;
}

// Stop capture: drain the ring, finalize the WAV header, close, atomic rename.
// AS7-10 (DEV-007 §6): on ANY I/O error (writer-latched io_error, finalize
// failure, fclose failure) return a TYPED failure, do NOT rename the truncated
// .tmp (the existing target file is left UNCHANGED), and keep the .tmp as a
// recoverable artifact + diagnostics. Rename happens ONLY on full success.
DKPAS_API int dkpas_engine_stop_capture(dkpas_engine_t* e) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (!en->capture || !en->capture->active.load()) return DKPAS_ERR_STATE;
    CaptureState* c = en->capture;
    c->active.store(false, std::memory_order_release);
    if (c->writer) { c->writer->join(); delete c->writer; c->writer = nullptr; }
    int io_err = c->io_error.load(std::memory_order_relaxed);
    uint64_t cap = c->captured.load();
    // finalize + close: check both. A failure here is also a typed error.
    bool ok = (io_err == 0);
    if (ok) {
        ok = finalize_wav(c->fp, cap, c->ch, 24);
    }
    if (std::fclose(c->fp) != 0) ok = false;  // fclose flushes; its rc matters
    c->fp = nullptr;
    if (!ok) {
        // Do NOT rename: keep the recoverable .tmp; the old target is untouched.
        // Return the latched error code (or DEVICE if finalize/close failed).
        return io_err != 0 ? io_err : DKPAS_ERR_DEVICE;
    }
    // atomic commit: rename tmp -> final (existing target replaced only on success)
    if (std::rename(c->tmp_path.c_str(), c->path.c_str()) != 0) {
        // rename failed (cross-device? permission?): keep .tmp, old file kept.
        return DKPAS_ERR_DEVICE;
    }
    return DKPAS_OK;
}

// Capture telemetry: samples written, samples dropped (overflow).
DKPAS_API int dkpas_engine_get_capture_info(dkpas_engine_t* e, int64_t* start_frame, uint64_t* frames_written,
                                            uint64_t* frames_dropped, uint16_t* channels) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    CaptureState* c = en->capture;
    uint16_t ch = c ? c->ch : en->channels;
    if (ch == 0) ch = 1;
    if (start_frame) *start_frame = c ? c->start_frame.load(std::memory_order_acquire) : -1;
    if (frames_written) *frames_written = c ? c->captured.load() / ch : 0;      // complete frames only
    if (frames_dropped) *frames_dropped = c ? c->dropped.load() / ch : 0;
    if (channels) *channels = ch;
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_get_capture_status(dkpas_engine_t* e, uint64_t* captured, uint64_t* dropped) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (!en->capture) { if (captured) *captured = 0; if (dropped) *dropped = 0; return DKPAS_OK; }
    if (captured) *captured = en->capture->captured.load();
    if (dropped) *dropped = en->capture->dropped.load();
    return DKPAS_OK;
}

// ---- Test hooks (NOT for production use; deterministic AS6R-03/04 tests) ----
// Pause the reclaimer so a test can deterministically saturate the retire ring.
DKPAS_API void dkpas_engine_test_pause_capture_writer(dkpas_engine_t* e, int paused) {
    if (!e || !((Engine*)e)->capture) return;
    ((Engine*)e)->capture->writer_paused.store(paused != 0, std::memory_order_release);
}
DKPAS_API void dkpas_engine_test_pause_reclaimer(dkpas_engine_t* e, int paused) {
    if (!e) return;
    ((Engine*)e)->reclaim_paused.store(paused != 0, std::memory_order_release);
}
// Live graph count (created - destroyed). After shutdown this MUST be 0.
DKPAS_API uint64_t dkpas_test_graphs_live(void) {
    return dkpas::g_graphs_live.load(std::memory_order_acquire);
}
// Push a synthetic metric sample (AS6R-04 wrap/concurrent-reader test).
DKPAS_API void dkpas_engine_test_push_metric(dkpas_engine_t* e, double us) {
    if (!e) return;
    ((Engine*)e)->cb_us.push(us);
}

static double percentile_sorted(double* sorted, uint64_t n, double p) {
    if (n == 0) return 0.0;
    uint64_t idx = (uint64_t)(p / 100.0 * (n - 1));
    return sorted[idx];
}

DKPAS_API int dkpas_engine_get_rt_metrics(dkpas_engine_t* e, dkpas_rt_metrics_t* out) {
    if (!e || !out) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    std::memset(out, 0, sizeof(*out));
    auto s = RTInstrument::instance().snapshot();
    out->blocks = en->callbacks.load();
    out->callbacks = en->callbacks.load();
    out->generation = en->generation.load();
    out->alloc_count = s.alloc_count;
    out->free_count = s.free_count;
    out->lock_count = s.lock_count;
    out->violation_detected = s.violation_detected ? 1 : 0;
    out->deadline_misses = en->deadline_misses.load();
    out->frames_in = en->frames_in.load();
    out->frames_out = en->frames_out.load();
    // AS6R-04: per-slot sequence-stamped snapshot. snapshot() collects only
    // stable (even-seq, unchanged on re-read) samples, discarding any slot the
    // producer was mid-write on or overwrote during the read. Formally race-free.
    double tmp[dkpas::MetricRing::CAP];
    uint32_t take = en->cb_us.snapshot(tmp, dkpas::MetricRing::CAP);
    if (take > 0) {
        std::sort(tmp, tmp + take);
        out->p50_us = percentile_sorted(tmp, take, 50);
        out->p95_us = percentile_sorted(tmp, take, 95);
        out->p99_us = percentile_sorted(tmp, take, 99);
        out->max_us = tmp[take - 1];
    }
    return DKPAS_OK;
}

// ---------------- R1-E: Live session ----------------
static dkpas::LiveTrackDef* live_def(CompiledGraphV2* gr, const char* track_id, bool create) {
    if (!track_id || !track_id[0] || std::strlen(track_id) > 200) return nullptr;
    const uint64_t key = dkpas::node_key(track_id);
    for (auto& d : gr->live) if (d.key == key) return d.id == track_id ? &d : nullptr;
    if (!create || gr->live.size() >= dkpas::LIVE_MAX_TRACKS) return nullptr;
    gr->live.emplace_back();
    gr->live.back().id = track_id;
    gr->live.back().key = key;
    return &gr->live.back();
}

static dkpas::LiveSlot* live_slot(CompiledGraphV2* gr, const char* track_id, uint32_t slot) {
    dkpas::LiveTrackDef* d = live_def(gr, track_id, false);
    if (!d || slot >= dkpas::LIVE_MAX_SLOTS) return nullptr;
    if (d->slots.size() <= slot) d->slots.resize(slot + 1);
    return &d->slots[slot];
}

DKPAS_API int dkpas_graph_live_track(dkpas_graph_t* g, const char* track_id, const char* audio_node,
                                     const char* midi_node, const char* gate_node) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    dkpas::LiveTrackDef* d = live_def(gr, track_id, true);
    if (!d) return DKPAS_ERR_INVALID;
    d->audio_id = audio_node ? audio_node : "";
    d->midi_id = midi_node ? midi_node : "";
    d->gate_id = gate_node ? gate_node : "";
    return DKPAS_OK;
}

static inline void live_pan(float pan, float& l, float& r) {    // the clip player's constant-power pan (unity at 0)
    if (pan == 0.0f) { l = r = 1.0f; return; }
    double a = ((double)pan + 1.0) * 0.25 * std::numbers::pi;
    l = (float)std::cos(a);
    r = (float)std::sin(a);
}

DKPAS_API int dkpas_graph_live_audio_slot(dkpas_graph_t* g, const char* track_id, uint32_t slot, uint64_t asset,
                                          uint64_t src, uint64_t len, uint64_t start, uint64_t loop_start,
                                          uint64_t loop_end, int loop, float gain, float pan, uint64_t fade_in,
                                          uint64_t fade_out, int reverse) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    dkpas::AssetRef a = dkpas::asset_lookup(asset);
    if (!a) return DKPAS_ERR_INVALID;
    if (a->sample_rate != gr->sample_rate) return DKPAS_ERR_UNSUPPORTED;
    if (len == 0 || src >= a->frames || len > a->frames - src || start >= len || !std::isfinite(gain) || gain < 0 ||
        gain > 16 || !std::isfinite(pan) || pan < -1 || pan > 1 || fade_in > len || fade_out > len ||
        (loop && !(loop_start < loop_end && loop_end <= len)))
        return DKPAS_ERR_INVALID;
    dkpas::LiveSlot* s = live_slot(gr, track_id, slot);
    if (!s) return DKPAS_ERR_INVALID;
    *s = dkpas::LiveSlot{};
    s->valid = true; s->midi = false; s->asset = std::move(a);
    s->src = src; s->len = len; s->start = start; s->loop = loop != 0;
    s->loop_start = loop ? loop_start : 0; s->loop_end = loop ? loop_end : 0;
    s->gain = gain; s->fade_in = fade_in; s->fade_out = fade_out; s->reverse = reverse != 0;
    live_pan(pan, s->gl, s->gr);
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_live_midi_slot(dkpas_graph_t* g, const char* track_id, uint32_t slot, uint32_t n,
                                         const double* beats, const uint8_t* kinds, const uint8_t* ch_,
                                         const uint8_t* d1, const uint8_t* d2, double len_b, double start_b,
                                         double loop_start_b, double loop_end_b, int loop) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    if ((n && (!beats || !kinds || !ch_ || !d1 || !d2)) || n > dkpas::MAX_MIDI_EVENTS) return DKPAS_ERR_INVALID;
    if (!(std::isfinite(len_b) && len_b > 0 && len_b <= 1e6) || !(start_b >= 0 && start_b < len_b) ||
        (loop && !(loop_start_b >= 0 && loop_start_b < loop_end_b && loop_end_b <= len_b)))
        return DKPAS_ERR_INVALID;
    std::vector<dkpas::LiveBeatEvent> evs;
    evs.reserve(n);
    for (uint32_t k = 0; k < n; ++k) {
        if (!std::isfinite(beats[k]) || beats[k] < 0 || beats[k] > len_b || kinds[k] > dkpas::MIDI_KIND_MAX ||
            ch_[k] > 15 || d1[k] > 127 || d2[k] > 127)
            return DKPAS_ERR_INVALID;
        dkpas::LiveBeatEvent e;
        e.beat = beats[k];
        e.ev.kind = (dkpas::MidiKind)kinds[k]; e.ev.channel = ch_[k]; e.ev.data1 = d1[k]; e.ev.data2 = d2[k];
        evs.push_back(e);
    }
    std::stable_sort(evs.begin(), evs.end(), [](const dkpas::LiveBeatEvent& a, const dkpas::LiveBeatEvent& b) {
        if (a.beat != b.beat) return a.beat < b.beat;
        return (a.ev.kind == dkpas::MidiKind::NoteOff ? 0 : 1) < (b.ev.kind == dkpas::MidiKind::NoteOff ? 0 : 1);
    });
    dkpas::LiveSlot* s = live_slot(gr, track_id, slot);
    if (!s) return DKPAS_ERR_INVALID;
    *s = dkpas::LiveSlot{};
    s->valid = true; s->midi = true; s->events = std::move(evs);
    s->len_b = len_b; s->start_b = start_b; s->loop = loop != 0;
    s->loop_start_b = loop ? loop_start_b : 0.0; s->loop_end_b = loop ? loop_end_b : len_b;
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_live_follow(dkpas_graph_t* g, const char* track_id, uint32_t slot, double after_beats,
                                      uint32_t action) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    dkpas::LiveTrackDef* d = live_def(gr, track_id, false);
    if (!d || slot >= d->slots.size() || !d->slots[slot].valid || action > dkpas::FOLLOW_OTHER ||
        !(std::isfinite(after_beats) && after_beats >= 0 && after_beats <= 1e6))
        return DKPAS_ERR_INVALID;
    if (action != dkpas::FOLLOW_NONE && after_beats < 1.0 / 64.0) return DKPAS_ERR_INVALID;
    d->slots[slot].follow = (uint8_t)action;
    d->slots[slot].follow_b = after_beats;
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_set_ppq(dkpas_graph_t* g, uint32_t ppq) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    if (ppq > 96000) return DKPAS_ERR_INVALID;
    gr->tempo.ppq = (double)ppq;
    return DKPAS_OK;
}

DKPAS_API int dkpas_graph_live_scene(dkpas_graph_t* g, uint32_t scene, double bpm) {
    auto* gr = owned_graph(g);
    if (!gr) return DKPAS_ERR_STATE;
    if (scene >= dkpas::LIVE_MAX_SLOTS || !(bpm == 0.0 || (bpm >= 1.0 && bpm <= 999.0))) return DKPAS_ERR_INVALID;
    if (gr->scene_bpm.size() <= scene) gr->scene_bpm.resize(scene + 1, 0.0);
    gr->scene_bpm[scene] = bpm;
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_live_command(dkpas_engine_t* e, uint32_t op, const char* track_id, int32_t slot,
                                        double quant, uint32_t flags, double bpm, uint64_t* seq_out) {
    if (!e || op < dkpas::LIVE_OP_LAUNCH || op > dkpas::LIVE_OP_RESET || !std::isfinite(quant) ||
        quant > 64.0 || quant < -64.0 || !std::isfinite(bpm))
        return DKPAS_ERR_INVALID;
    if (op == dkpas::LIVE_OP_TEMPO && !(bpm >= 1.0 && bpm <= 999.0)) return DKPAS_ERR_INVALID;
    if ((op == dkpas::LIVE_OP_LAUNCH || op == dkpas::LIVE_OP_SCENE) && (slot < 0 || slot >= (int32_t)dkpas::LIVE_MAX_SLOTS))
        return DKPAS_ERR_INVALID;
    if ((op == dkpas::LIVE_OP_LAUNCH || op == dkpas::LIVE_OP_STOP || op == dkpas::LIVE_OP_CANCEL) &&
        (!track_id || !track_id[0]))
        return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (en->state.load() == State::CLOSED) return DKPAS_ERR_STATE;
    dkpas::LiveCmd c;
    c.op = (uint8_t)op;
    c.key = track_id && track_id[0] ? dkpas::node_key(track_id) : 0;
    c.slot = slot; c.quant = quant; c.flags = flags; c.bpm = bpm;
    std::lock_guard<std::mutex> lk(en->live.cmd_mu);
    c.seq = en->live.next_seq + 1;
    if (!en->live.cmds.push(c)) return DKPAS_ERR_BUSY;
    en->live.next_seq = c.seq;
    if (seq_out) *seq_out = c.seq;
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_live_events(dkpas_engine_t* e, dkpas_live_event_t* out, uint32_t max, uint32_t* got) {
    if (!e || !got || (max && !out)) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    std::lock_guard<std::mutex> lk(en->live.evt_mu);
    uint32_t k = 0;
    dkpas::LiveEvt ev;
    while (k < max && en->live.evts.pop(ev)) {
        out[k].kind = ev.kind; out[k].slot = ev.slot; out[k].sample = ev.sample; out[k].beat = ev.beat;
        out[k].track = ev.key; out[k].seq = ev.seq; out[k].fade = ev.fade;
        std::memcpy(out[k].midi, ev.midi, 4);
        ++k;
    }
    *got = k;
    return DKPAS_OK;
}

// Clear the Live state (project change). Stopped engine: applied now (no callback runs); playing: queued.
DKPAS_API int dkpas_engine_live_reset(dkpas_engine_t* e) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    const State s = en->state.load();
    if (s == State::PLAYING || s == State::RECORDING)
        return dkpas_engine_live_command(e, dkpas::LIVE_OP_RESET, nullptr, -1, 0.0, 0, 0.0, nullptr);
    wait_quiescent(en);
    {
        std::lock_guard<std::mutex> lk(en->live.cmd_mu);
        dkpas::LiveCmd c;
        while (en->live.cmds.pop(c)) {}
    }
    en->live.n = 0;
    en->live.n_tempo = 0;
    en->live.generation = ~0ull;
    en->live.last_end = -1;
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_live_capture_midi(dkpas_engine_t* e, int on) {
    if (!e) return DKPAS_ERR_INVALID;
    ((Engine*)e)->live.capture_midi.store(on != 0, std::memory_order_relaxed);
    return DKPAS_OK;
}

DKPAS_API int dkpas_engine_live_stats(dkpas_engine_t* e, uint64_t* events_dropped, uint64_t* midi_dropped) {
    if (!e) return DKPAS_ERR_INVALID;
    Engine* en = (Engine*)e;
    if (events_dropped) *events_dropped = en->live.evt_dropped.load();
    if (midi_dropped) *midi_dropped = en->live.mev_dropped.load();
    return DKPAS_OK;
}

} // extern "C"
