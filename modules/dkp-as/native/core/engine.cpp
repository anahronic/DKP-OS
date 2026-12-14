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
#include "spsc.h"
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

// AS7-10: the writer checks every 3-byte sample write. On a short write it
// latches io_error, stops writing further samples, but keeps DRAINING the ring
// (pop+discard) so the RT producer never blocks on a full ring — overflow is
// counted honestly in `dropped`. Only fully-written samples increment `captured`.
static void capture_writer(CaptureState* c) {
    float tmp[1024];
    while (c->active.load(std::memory_order_acquire) || c->ring.size_approx() > 0) {
        if (c->writer_paused.load(std::memory_order_acquire) && c->active.load(std::memory_order_acquire)) {
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
            continue;
        }
        std::size_t n = 0;
        float f;
        while (n < 1024 && c->ring.pop(f)) tmp[n++] = f;
        if (n > 0) {
            if (c->io_error.load(std::memory_order_relaxed) == 0) {
                std::size_t written = 0;
                for (std::size_t i = 0; i < n; ++i) {
                    // D6: a 32-bit RIFF size cannot describe more than 4 GiB — stop with a typed error before
                    // the header would overflow (no silent wrap-around)
                    if (c->data_bytes + 3 > 0xFFFFFFFFull - 36) {
                        c->io_error.store(DKPAS_ERR_OVERFLOW, std::memory_order_relaxed);
                        break;
                    }
                    int32_t s = (int32_t)std::lround(tmp[i] * 8388607.0f);
                    if (s > 8388607) {
                        s = 8388607;
                    }
                    if (s < -8388608) {
                        s = -8388608;
                    }
                    uint8_t b[3] = {(uint8_t)(s & 0xff), (uint8_t)((s >> 8) & 0xff), (uint8_t)((s >> 16) & 0xff)};
                    if (std::fwrite(b, 1, 3, c->fp) != 3) {
                        // short write (RLIMIT_FSIZE, ENOSPC, ...): latch first
                        // error, stop writing, keep draining so producer is free.
                        c->io_error.store(DKPAS_ERR_DEVICE, std::memory_order_relaxed);
                        break;
                    }
                    ++written;
                    c->data_bytes += 3;
                }
                if (written > 0) {
                    c->captured.fetch_add(written, std::memory_order_relaxed);
                }
            }
            // after an error we still pop the rest of this batch above next loop;
            // the ring is drained so dropped reflects true overflow.
        } else {
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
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
    for (uint32_t i = 0; i < g->bus_count; ++i) if (g->buses[i].data) std::free(g->buses[i].data);
    for (uint32_t i = 0; i < g->node_count; ++i)
        for (uint32_t c = 0; c < 2; ++c) if (g->nodes[i].pdc_ring[c]) std::free(g->nodes[i].pdc_ring[c]);
    delete g;
    g_graphs_live.fetch_sub(1, std::memory_order_relaxed);
}

static void reclaimer_loop(Engine* e) {
    while (e->reclaim_running.load(std::memory_order_acquire)) {
        if (!e->reclaim_paused.load(std::memory_order_acquire)) {
            CompiledGraphV2* g = nullptr;
            while (e->retire.pop(g)) destroy_graph(g);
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
using dkpas::GraphNode;
using dkpas::NodeKind;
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
        if (g && g->valid) g->reset_runtime_state();
    }
}

// Apply live MIDI events (block-accurate: voices triggered at block start).
// AS4R-07: the events parameter is now consumed, not ignored.
static void apply_live_midi(Engine* e, CompiledGraphV2* g, uint32_t n_events, const void* events) {
    if (!g || !g->valid || n_events == 0 || !events) return;
    const dkpas_midi_event_t* evs = (const dkpas_midi_event_t*)events;
    for (uint32_t k = 0; k < n_events; ++k) {
        const dkpas_midi_event_t& ev = evs[k];
        if (ev.kind > 2) continue;             // 0=NoteOff,1=NoteOn,2=CC
        if (ev.channel > 15) continue;
        for (uint32_t i = 0; i < g->node_count; ++i) {
            if (g->nodes[i].kind != NodeKind::Instrument) continue;
            auto& pool = g->voice_pools[g->nodes[i].voice_pool_idx];
            if (ev.kind == 1 && ev.data2 > 0) {            // NoteOn
                uint32_t slot = dkpas::MAX_VOICES;
                for (uint32_t v = 0; v < dkpas::MAX_VOICES; ++v) if (!pool[v].active) { slot = v; break; }
                if (slot == dkpas::MAX_VOICES) slot = 0;   // voice steal
                pool[slot] = dkpas::Voice{};
                pool[slot].active = true;
                pool[slot].midi_note = ev.data1;
                pool[slot].channel = ev.channel;
                pool[slot].freq = dkpas::midi_to_freq(ev.data1);
                pool[slot].amp = ev.data2 / 127.0f;
                pool[slot].stage = dkpas::Voice::Stage::Attack;
            } else if (ev.kind == 0 || (ev.kind == 1 && ev.data2 == 0)) {  // NoteOff
                for (auto& v : pool)
                    if (v.active && v.midi_note == ev.data1 && v.channel == ev.channel
                        && v.stage != dkpas::Voice::Stage::Release && v.stage != dkpas::Voice::Stage::Off)
                        v.stage = dkpas::Voice::Stage::Release;
            }
            break;  // one instrument per event for now
        }
    }
}

extern "C" {

DKPAS_API uint64_t dkpas_api_version(void) { return DKPAS_API_VERSION; }

DKPAS_API dkpas_engine_t* dkpas_engine_create(uint32_t sr, uint16_t ch, uint16_t bs) {
    if (sr == 0 || sr > 768000 || ch == 0 || ch > 8 || bs == 0 || bs > dkpas::MAX_BLOCK) return nullptr;
    auto* e = new (std::nothrow) Engine();
    if (!e) return nullptr;
    e->sample_rate = sr; e->channels = ch; e->block_size = bs;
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
    if (g && g->valid) g->reset_runtime_state();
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
                        uint32_t n_events, const void* events) {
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
    {   // D4: live parameters for the active graph (bounded per block; no allocation, no lock)
        Engine::ParamMsg m;
        for (uint32_t k = 0; k < 256 && en->params.pop(m); ++k) {
            int32_t i = g->find_key(m.key);
            if (i < 0 || g->nodes[i].kind != NodeKind::Gain) {
                en->param_dropped.fetch_add(1, std::memory_order_relaxed);
            } else if (m.param == DKPAS_PARAM_GAIN_LINEAR) {
                g->nodes[i].gain_target = m.value;
            } else {
                g->nodes[i].pan_target = m.value;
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
    g->input_ptr = in ? en->input_buf : nullptr;   // AS6R-05/6D: route input to Input nodes
    apply_live_midi(en, g, n_events, events);          // AS4R-07
    g->process_block((uint64_t)en->position.load(std::memory_order_acquire), frames, en->master_buf);
    en->position.fetch_add(frames, std::memory_order_release);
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
    return render_block(en, in, out, frames, n_events, events);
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
    bool expected = false;
    if (!gr->engine_owned.compare_exchange_strong(expected, true)) return DKPAS_ERR_INVALID;
    if (!en->pending.push(gr)) {
        gr->engine_owned.store(false, std::memory_order_release);
        return DKPAS_ERR_BUSY;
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
    if (sr == 0 || ch == 0 || ch > 8) return nullptr;
    auto* g = new (std::nothrow) CompiledGraphV2();
    if (!g) return nullptr;
    g->sample_rate = sr; g->channels = ch;
    dkpas::g_graphs_live.fetch_add(1, std::memory_order_relaxed);
    dkpas::graph_register(g);
    return (dkpas_graph_t*)g;
}

DKPAS_API int dkpas_graph_add_oscillator(dkpas_graph_t* g, const char* id, double freq, int wt, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    if (freq < 0 || freq > 20000.0) return DKPAS_ERR_INVALID;
    if (wt < 0 || wt > 3) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;
    GraphNode n; n.kind = NodeKind::Oscillator; std::strncpy(n.id, id, 63);
    n.osc.set(freq, gr->sample_rate, (dkpas::WaveType)wt);
    std::strncpy(n.out_bus, out_bus ? out_bus : "master", 63);
    n.in_bus[0] = 0;
    return gr->add_node(n) >= 0 ? DKPAS_OK : DKPAS_ERR_INVALID;
}

// AS6R-05/6D: an Input node routes the engine's interleaved input buffer to its
// out_bus (passthrough/capture). Used by fake-device tests and the capture path.
DKPAS_API int dkpas_graph_add_input(dkpas_graph_t* g, const char* id, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;
    GraphNode n; n.kind = NodeKind::Input; std::strncpy(n.id, id, 63);
    n.in_bus[0] = 0;
    std::strncpy(n.out_bus, out_bus ? out_bus : "master", 63);
    return gr->add_node(n) >= 0 ? DKPAS_OK : DKPAS_ERR_INVALID;
}

DKPAS_API int dkpas_graph_add_gain(dkpas_graph_t* g, const char* id, float gain_db, float pan, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    if (!std::isfinite(gain_db) || pan < -1.0f || pan > 1.0f) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;
    GraphNode n; n.kind = NodeKind::Gain; std::strncpy(n.id, id, 63);
    n.gain.gain_linear = std::pow(10.0f, gain_db / 20.0f); n.gain.pan = pan;
    std::strncpy(n.out_bus, out_bus ? out_bus : "master", 63);
    return gr->add_node(n) >= 0 ? DKPAS_OK : DKPAS_ERR_INVALID;
}

static bool param_value_ok(int param, float value) {
    if (!std::isfinite(value)) return false;
    if (param == DKPAS_PARAM_GAIN_LINEAR) return value >= 0.0f && value <= 16.0f;
    if (param == DKPAS_PARAM_PAN) return value >= -1.0f && value <= 1.0f;
    if (param == DKPAS_PARAM_PAN_LAW_ALWAYS) return value == 0.0f || value == 1.0f;
    return false;
}

DKPAS_API int dkpas_graph_set_param(dkpas_graph_t* g, const char* node_id, int param, float value) {
    if (!g || !node_id || !param_value_ok(param, value)) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;
    int32_t i = gr->find_key(dkpas::node_key(node_id));
    if (i < 0 || gr->nodes[i].kind != NodeKind::Gain) return DKPAS_ERR_INVALID;
    if (param == DKPAS_PARAM_GAIN_LINEAR) { gr->nodes[i].gain.gain_linear = value; gr->nodes[i].gain_target = value; }
    else if (param == DKPAS_PARAM_PAN) { gr->nodes[i].gain.pan = value; gr->nodes[i].pan_target = value; }
    else { gr->nodes[i].pan_law_always = value != 0.0f; }
    return DKPAS_OK;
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

DKPAS_API int dkpas_graph_add_delay(dkpas_graph_t* g, const char* id, uint32_t delay_samples, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    if (delay_samples > dkpas::MAX_BLOCK) return DKPAS_ERR_INVALID;   // bounded
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;
    GraphNode n; n.kind = NodeKind::Delay; std::strncpy(n.id, id, 63);
    n.creative_latency = delay_samples; n.algo_latency = 0;
    std::strncpy(n.out_bus, out_bus ? out_bus : "master", 63);
    return gr->add_node(n) >= 0 ? DKPAS_OK : DKPAS_ERR_INVALID;
}

DKPAS_API int dkpas_graph_add_latency_node(dkpas_graph_t* g, const char* id, uint32_t latency, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    if (latency > dkpas::MAX_BLOCK) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;
    GraphNode n; n.kind = NodeKind::Delay; std::strncpy(n.id, id, 63);
    n.creative_latency = latency; n.algo_latency = latency;
    std::strncpy(n.out_bus, out_bus ? out_bus : "master", 63);
    return gr->add_node(n) >= 0 ? DKPAS_OK : DKPAS_ERR_INVALID;
}

DKPAS_API int dkpas_graph_set_in_bus(dkpas_graph_t* g, const char* node_id, const char* in_bus) {
    if (!g || !node_id) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;
    for (uint32_t i = 0; i < gr->node_count; ++i)
        if (std::strcmp(gr->nodes[i].id, node_id) == 0) {
            std::strncpy(gr->nodes[i].in_bus, in_bus ? in_bus : "", 63);
            gr->nodes[i].in_bus[63] = 0;
            return DKPAS_OK;
        }
    return DKPAS_ERR_INVALID;
}

DKPAS_API int dkpas_graph_add_midi_instrument(dkpas_graph_t* g, const char* id, const char* out_bus) {
    if (!g || !id) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;
    GraphNode n; n.kind = NodeKind::Instrument; std::strncpy(n.id, id, 63);
    std::strncpy(n.out_bus, out_bus ? out_bus : "master", 63);
    int32_t idx = gr->add_node(n);
    return idx >= 0 ? DKPAS_OK : DKPAS_ERR_INVALID;
}

DKPAS_API int dkpas_graph_add_audio_clip(dkpas_graph_t* g, const char* id, const float* data, uint32_t channels,
                               uint32_t frames, uint32_t start, uint32_t length, const char* out_bus) {
    if (!g || !id || !data) return DKPAS_ERR_INVALID;
    if (channels == 0 || channels > 8 || frames == 0) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;
    GraphNode n; n.kind = NodeKind::AudioClip; std::strncpy(n.id, id, 63);
    n.clip_start = start; n.clip_length = length; n.clip_ch = channels; n.clip_frames = frames;
    std::strncpy(n.out_bus, out_bus ? out_bus : "master", 63);
    size_t need = (size_t)channels * frames;
    if (gr->clip_pool_used + need > CompiledGraphV2::CLIP_POOL_FLOATS) return DKPAS_ERR_NOMEM;
    n.clip_data = gr->clip_pool.data() + gr->clip_pool_used;
    std::memcpy(n.clip_data, data, need * sizeof(float));
    gr->clip_pool_used += (uint32_t)need;
    return gr->add_node(n) >= 0 ? DKPAS_OK : DKPAS_ERR_INVALID;
}

// AS4R-06: full validation of all pointer/length/kind/channel/value/timestamp
// inputs; typed rejection (DKPAS_ERR_OVERFLOW) instead of silent truncation.
DKPAS_API int dkpas_graph_add_midi(dkpas_graph_t* g, const char* node_id, const uint32_t* samples,
                         const uint8_t* kinds, const uint8_t* ch_, const uint8_t* d1,
                         const uint8_t* d2, uint32_t n) {
    if (!g || !node_id) return DKPAS_ERR_INVALID;
    if (n == 0) return DKPAS_OK;
    if (!samples || !kinds || !ch_ || !d1 || !d2) return DKPAS_ERR_INVALID;  // all required when n>0
    if (n > dkpas::MAX_MIDI_EVENTS) return DKPAS_ERR_OVERFLOW;               // no silent truncation
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;
    for (uint32_t k = 0; k < n; ++k) {
        if (kinds[k] > 2) return DKPAS_ERR_INVALID;            // 0=NoteOff,1=NoteOn,2=CC
        if (ch_[k] > 15) return DKPAS_ERR_INVALID;
        if (d1[k] > 127 || d2[k] > 127) return DKPAS_ERR_INVALID;
    }
    for (uint32_t i = 0; i < gr->node_count; ++i)
        if (gr->nodes[i].kind == NodeKind::Instrument && std::strcmp(gr->nodes[i].id, node_id) == 0) {
            auto& sched = gr->midi_schedules[gr->nodes[i].voice_pool_idx];
            sched.count = 0;
            for (uint32_t k = 0; k < n; ++k) {
                MidiEvent ev; ev.sample = samples[k]; ev.kind = (MidiKind)kinds[k];
                ev.channel = ch_[k]; ev.data1 = d1[k]; ev.data2 = d2[k];
                sched.add(samples[k], ev);
            }
            sched.sort();
            return DKPAS_OK;
        }
    return DKPAS_ERR_INVALID;
}

DKPAS_API int dkpas_graph_prepare(dkpas_graph_t* g) {
    if (!g) return DKPAS_ERR_INVALID;
    auto* gr = (CompiledGraphV2*)g;
    if (gr->engine_owned.load()) return DKPAS_ERR_STATE;   // cannot re-prepare a transferred graph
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

} // extern "C"
