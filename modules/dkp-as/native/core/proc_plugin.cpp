// core/proc_plugin.cpp (DKP-DEV-011-R1, stage D) — graph node of an out-of-process plugin (CLAP / VST 3).
//
// The node re-blocks audio into chunks of the host's fixed `block` size and exchanges them with the plugin host
// through plugin_shm.h. Chunk k is submitted when it is full, processed by the host while chunk k+1 fills, and
// played while chunk k+2 fills: the node reports latency = 2 * block + the plugin's own latency (compensated by
// PDC everywhere in the graph; the audio thread never waits for the other process). On the audio thread it
// never waits: a chunk that is not finished in time becomes silence and is counted (misses); in offline rendering
// it waits for every chunk (bounded), so an export never misses. MIDI and parameter changes keep their frame
// offsets inside the chunk. A crashed or stopped host produces silence (the session stays open).
#include "dkpas/graph.h"
#include "dkpas/params.h"
#include "dkpas/plugin_shm.h"
#include "dkpas/processors.h"
#include "dkpas/audio_shm.h"
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstring>
#include <thread>

namespace dkpas {

struct PluginProc : Processor, PluginHostLink {
    dkp_audio::Mapping map;
    dkp_plugin::Header* h = nullptr;
    std::uint32_t B = 256, nin = 0, nout = 2, plugin_latency = 0, plugin_tail = 0;
    std::vector<float> in_fifo, out_fifo;
    std::uint32_t fill = 0;
    std::uint64_t submitted = 0;
    bool started = false;
    std::array<dkp_plugin::Event, dkp_plugin::MAX_EVENTS> pev{};
    std::uint32_t npev = 0;
    std::array<dkp_plugin::ParamChange, dkp_plugin::MAX_PCHANGES> ppc{};
    std::uint32_t nppc = 0;
    std::array<std::int64_t, MAX_PARAMS> map_id{};      // node param slot -> plugin param id (-1 = unmapped)
    std::array<double, MAX_PARAMS> map_lo{}, map_hi{}, cur{};
    std::atomic<std::uint64_t> misses{0}, chunks{0};
    bool host_dead = false;
    std::uint64_t dead_beat = 0;
    BlockMeter m;

    PluginProc() { map_id.fill(-1); cur.fill(std::nan("")); }
    bool attach(const char* path, std::string& err) override {
        if (!map.open(path) || map.size() < sizeof(dkp_plugin::Header)) { err = "cannot map the plugin host file"; return false; }
        auto* hh = (dkp_plugin::Header*)map.data();
        if (std::memcmp(hh->magic, dkp_plugin::MAGIC, 8) != 0 || hh->version != dkp_plugin::VERSION ||
            hh->header_size != sizeof(dkp_plugin::Header) || hh->slot_size != sizeof(dkp_plugin::Slot) ||
            hh->block < 16 || hh->block > dkp_plugin::MAX_BLOCK || hh->in_channels > dkp_plugin::MAX_CH ||
            hh->out_channels == 0 || hh->out_channels > dkp_plugin::MAX_CH ||
            hh->state.load(std::memory_order_acquire) != dkp_plugin::H_READY) {
            err = "the plugin host file is not a ready DKP plugin stream";
            map.close();
            return false;
        }
        h = hh;
        B = hh->block; nin = hh->in_channels; nout = hh->out_channels;
        plugin_latency = std::min<std::uint32_t>(hh->latency.load(), MAX_LATENCY - B);
        const std::uint32_t t = hh->tail.load();
        plugin_tail = t == 0xffffffffu ? 10u * 48000u : t;
        return true;
    }
    bool map_param(std::uint32_t slot, std::uint32_t plugin_id, double lo, double hi) override {
        if (slot >= MAX_PARAMS || !(lo <= hi) || !std::isfinite(lo) || !std::isfinite(hi)) return false;
        map_id[slot] = plugin_id; map_lo[slot] = lo; map_hi[slot] = hi;
        return true;
    }
    bool prepare(double, std::uint32_t, std::uint32_t ch) override {
        if (!h) return false;                                  // a plugin node without a host cannot prepare
        in_fifo.assign((std::size_t)dkp_plugin::MAX_CH * B, 0.0f);
        out_fifo.assign((std::size_t)dkp_plugin::MAX_CH * B, 0.0f);
        (void)ch;
        return true;
    }
    std::uint32_t latency() const override { return 2 * B + plugin_latency; }
    std::uint32_t tail() const override { return plugin_tail; }
    bool param_ok(std::uint32_t id, float v) const override {
        return id < MAX_PARAMS && map_id[id] >= 0 && std::isfinite(v) && v >= map_lo[id] && v <= map_hi[id];
    }
    void set_param(std::uint32_t id, float v) override {
        if (id < MAX_PARAMS && map_id[id] >= 0) push_change(id, v);
    }
    float get_param(std::uint32_t id) const override { return id < MAX_PARAMS ? (float)cur[id] : 0.0f; }
    bool meter(float* o) const override { m.read(o); return true; }
    bool wants_midi() const override { return true; }
    void reset() override {
        std::fill(in_fifo.begin(), in_fifo.end(), 0.0f);
        std::fill(out_fifo.begin(), out_fifo.end(), 0.0f);
        fill = 0; npev = 0; nppc = 0;
        // a seek drops queued changes: send the current value of every mapped parameter again with the next chunk
        for (std::uint32_t k = 0; k < MAX_PARAMS && nppc < dkp_plugin::MAX_PCHANGES; ++k)
            if (map_id[k] >= 0 && std::isfinite(cur[k])) ppc[nppc++] = {0, (std::uint32_t)map_id[k], cur[k]};
    }
    void push_change(std::uint32_t slot, double v) {
        if (cur[slot] == v) return;
        cur[slot] = v;
        if (nppc < dkp_plugin::MAX_PCHANGES) ppc[nppc++] = {fill, (std::uint32_t)map_id[slot], v};
    }
    // chunk boundary: take the result of the last submitted chunk, submit the one just filled
    void boundary(bool offline) {
        const std::uint32_t oc = nout;
        if (submitted) {
            std::uint64_t done = h->done_seq.load(std::memory_order_acquire);
            if (done < submitted && offline && !host_dead) {
                // offline: wait while the host is alive (its heartbeat moves); a crashed or hung host stops
                // beating — after 250 ms the chunk is a miss and later chunks no longer wait for it
                std::uint64_t beat = h->host_beat.load(std::memory_order_acquire);
                auto last = std::chrono::steady_clock::now();
                while (done < submitted && h->state.load(std::memory_order_acquire) == dkp_plugin::H_READY) {
                    std::this_thread::yield();
                    done = h->done_seq.load(std::memory_order_acquire);
                    const std::uint64_t b = h->host_beat.load(std::memory_order_acquire);
                    const auto now = std::chrono::steady_clock::now();
                    if (b != beat) { beat = b; last = now; }
                    else if (now - last > std::chrono::milliseconds(250)) { host_dead = true; break; }
                }
            }
            if (host_dead && h->host_beat.load(std::memory_order_acquire) != dead_beat) host_dead = false;
            dead_beat = h->host_beat.load(std::memory_order_acquire);
            if (done >= submitted) {
                const dkp_plugin::Slot& s = h->slot[submitted & 1];
                for (std::uint32_t c = 0; c < oc; ++c)
                    std::memcpy(out_fifo.data() + (std::size_t)c * B, s.out + (std::size_t)c * B, B * sizeof(float));
            } else {
                std::fill(out_fifo.begin(), out_fifo.end(), 0.0f);
                misses.fetch_add(1, std::memory_order_relaxed);
            }
        }
        if (h->state.load(std::memory_order_acquire) == dkp_plugin::H_READY &&
            h->done_seq.load(std::memory_order_acquire) >= submitted) {
            const std::uint64_t seq = submitted + 1;
            dkp_plugin::Slot& s = h->slot[seq & 1];
            for (std::uint32_t c = 0; c < nin; ++c)
                std::memcpy(s.in + (std::size_t)c * B, in_fifo.data() + (std::size_t)c * B, B * sizeof(float));
            std::memcpy(s.events, pev.data(), npev * sizeof(dkp_plugin::Event));
            std::memcpy(s.changes, ppc.data(), nppc * sizeof(dkp_plugin::ParamChange));
            s.n_events = npev; s.n_changes = nppc; s.frames = B;
            h->req_seq.store(seq, std::memory_order_release);
            submitted = seq;
            chunks.fetch_add(1, std::memory_order_relaxed);
        } else {
            misses.fetch_add(1, std::memory_order_relaxed);   // host busy or gone: this chunk is dropped
        }
        fill = 0; npev = 0; nppc = 0;
    }
    void process(ProcessContext& c) override {
        if (!h) return;
        if (!started) {                       // continue the numbering of a previous graph using this instance
            submitted = std::max(h->req_seq.load(std::memory_order_acquire), h->done_seq.load(std::memory_order_acquire));
            started = true;
        }
        std::uint32_t e = 0;
        for (std::uint32_t i = 0; i < c.n; ++i) {
            while (e < c.n_events && c.events[e].sample <= (std::int64_t)i) {
                const MidiEvent& ev = c.events[e].ev;
                std::uint8_t st = 0, d1 = ev.data1, d2 = ev.data2;
                switch (ev.kind) {
                    case MidiKind::NoteOn: st = 0x90; break;
                    case MidiKind::NoteOff: st = 0x80; break;
                    case MidiKind::CC: st = 0xB0; break;
                    case MidiKind::PitchBend: st = 0xE0; break;
                    case MidiKind::ProgramChange: st = 0xC0; break;
                    case MidiKind::ChannelPressure: st = 0xD0; break;
                    case MidiKind::PolyPressure: st = 0xA0; break;
                    case MidiKind::AllNotesOff: st = 0xB0; d1 = 123; d2 = 0; break;
                    default: break;
                }
                if (st && npev < dkp_plugin::MAX_EVENTS) pev[npev++] = {fill, (std::uint8_t)(st | (ev.channel & 15)), d1, d2, 0};
                ++e;
            }
            if (c.autom && (i == 0 || ((c.pos + i) & 31) == 0)) {       // automation on the 32-sample grid
                for (std::uint32_t k = 0; k < MAX_PARAMS; ++k)
                    if (c.autom[k] && map_id[k] >= 0) push_change(k, std::clamp((double)c.autom[k][i], map_lo[k], map_hi[k]));
            }
            for (std::uint32_t ch = 0; ch < nin; ++ch)
                in_fifo[(std::size_t)ch * B + fill] = c.in ? c.in[std::min(ch, c.channels - 1)][i] : 0.0f;
            for (std::uint32_t ch = 0; ch < c.channels; ++ch)
                c.out[ch][i] = out_fifo[(std::size_t)std::min(ch, nout - 1) * B + fill];
            if (++fill == B) boundary(c.offline);
        }
        m.update(c.out, c.channels, c.n);
    }
    void clone_mapping(PluginHostLink* dst) const override {
        for (std::uint32_t k = 0; k < MAX_PARAMS; ++k)
            if (map_id[k] >= 0) dst->map_param(k, (std::uint32_t)map_id[k], map_lo[k], map_hi[k]);
    }
    bool stats(std::uint64_t* miss, std::uint64_t* chunk) const override {
        if (miss) *miss = misses.load();
        if (chunk) *chunk = chunks.load();
        return true;
    }
};

std::unique_ptr<Processor> make_plugin_processor() { return std::make_unique<PluginProc>(); }

}  // namespace dkpas
