// core/graph.cpp v0.3.0 — real bus wiring, per-path PDC, persistent MIDI voices.
// Zero heap allocation in process_block (all preallocated on prepare).
#include "dkpas/graph.h"
#include "dkpas/rt_guard.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <numbers>

namespace dkpas {

void MidiScheduleFixed::sort() {
    std::sort(events.begin(), events.begin() + count,
              [](const ScheduledMidi& a, const ScheduledMidi& b) { return a.sample < b.sample; });
}

int32_t CompiledGraphV2::bus_index(const char* name) const {
    if (!name || !name[0]) return -1;
    for (std::uint32_t i = 0; i < bus_count; ++i)
        if (std::strcmp(buses[i].name, name) == 0) return (int32_t)i;
    return -1;
}

std::uint64_t node_key(const char* id) {
    std::uint64_t h = 1469598103934665603ULL;
    for (; id && *id; ++id) { h ^= (unsigned char)*id; h *= 1099511628211ULL; }
    return h;
}

int32_t CompiledGraphV2::add_node(const GraphNode& n) {
    if (node_count >= MAX_NODES) { std::snprintf(error, sizeof(error), "max nodes"); return -1; }
    for (std::uint32_t i = 0; i < node_count; ++i)
        if (std::strcmp(nodes[i].id, n.id) == 0) { std::snprintf(error, sizeof(error), "dup id %s", n.id); return -1; }
    nodes[node_count] = n;
    nodes[node_count].key = node_key(n.id);
    nodes[node_count].gain_target = n.gain.gain_linear;
    nodes[node_count].pan_target = n.gain.pan;
    return (int32_t)node_count++;
}

int32_t CompiledGraphV2::find_key(std::uint64_t k) const {
    for (std::uint32_t i = 0; i < node_count; ++i)
        if (nodes[i].key == k) return (int32_t)i;
    return -1;
}

// Constant-power pan law, applied only when a pan is set (supplier behaviour: centre = unity on both sides).
static inline void pan_gains(float pan, std::uint32_t ch, float& l, float& r, bool always) {
    if (ch < 2 || (pan == 0.0f && !always)) { l = r = 1.0f; return; }
    double angle = (pan + 1.0f) * 0.25 * std::numbers::pi;
    l = (float)std::cos(angle); r = (float)std::sin(angle);
}

static void collect_bus(CompiledGraphV2& g, const char* name) {
    if (!name || !name[0]) return;
    if (g.bus_index(name) >= 0) return;
    if (g.bus_count >= MAX_BUSES) return;
    std::strncpy(g.buses[g.bus_count].name, name, 63);
    g.buses[g.bus_count].channels = g.channels;
    g.bus_count++;
}

bool CompiledGraphV2::prepare() {
    collect_bus(*this, "master");
    for (std::uint32_t i = 0; i < bus_count; ++i)
        if (std::strcmp(buses[i].name, "master") == 0 && i != 0) {
            BusBuffer tmp = buses[0]; buses[0] = buses[i]; buses[i] = tmp; break;
        }
    for (std::uint32_t i = 0; i < node_count; ++i) {
        collect_bus(*this, nodes[i].in_bus);
        collect_bus(*this, nodes[i].out_bus);
    }
    for (std::uint32_t i = 0; i < node_count; ++i) {
        if (nodes[i].in_bus[0] && bus_index(nodes[i].in_bus) < 0) {
            std::snprintf(error, sizeof(error), "node %s: unknown in_bus %s", nodes[i].id, nodes[i].in_bus);
            valid = false; return false;
        }
        if (!nodes[i].out_bus[0]) { std::snprintf(error, sizeof(error), "node %s: empty out_bus", nodes[i].id); valid=false; return false; }
        if (bus_index(nodes[i].out_bus) < 0) {
            std::snprintf(error, sizeof(error), "node %s: unknown out_bus %s", nodes[i].id, nodes[i].out_bus);
            valid = false; return false;
        }
    }
    for (std::uint32_t i = 0; i < bus_count; ++i)
        if (!buses[i].data) buses[i].data = (float*)std::malloc(sizeof(float) * buses[i].channels * MAX_BLOCK);
    for (std::uint32_t i = 0; i < node_count; ++i) {
        if (nodes[i].kind == NodeKind::Delay) {
            nodes[i].delay.channels = channels;
            nodes[i].delay.set_delay(nodes[i].creative_latency);
            nodes[i].delay.prepare(channels, sample_rate);
            // AS-QA-003-05: creative delay has algo_latency=0 (set by add_delay);
            // a latency_node (add_latency_node) keeps its reported algo_latency.
        }
    }
    // topo sort by bus deps (writers before readers)
    std::array<bool, MAX_NODES> done{};
    order_count = 0;
    for (std::uint32_t round = 0; round < node_count + 1 && order_count < node_count; ++round) {
        bool progressed = false;
        for (std::uint32_t i = 0; i < node_count; ++i) {
            if (done[i]) continue;
            if (!nodes[i].in_bus[0]) { order[order_count++] = i; done[i] = true; progressed = true; continue; }
            int32_t bi = bus_index(nodes[i].in_bus);
            if (bi < 0) { order[order_count++] = i; done[i] = true; progressed = true; continue; }
            bool ready = true;
            for (std::uint32_t j = 0; j < node_count; ++j) {
                if (done[j]) continue;
                if (bus_index(nodes[j].out_bus) == bi) { ready = false; break; }
            }
            if (ready) { order[order_count++] = i; done[i] = true; progressed = true; }
        }
        if (!progressed) break;
    }
    if (order_count < node_count) {
        std::snprintf(error, sizeof(error), "routing cycle (%u unresolved)", node_count - order_count);
        valid = false; return false;
    }
    // PDC by paths (path_latency = accumulated algo latency from sources)
    for (std::uint32_t i = 0; i < node_count; ++i) path_latency[i] = 0;
    for (std::uint32_t iter = 0; iter < node_count + 1; ++iter) {
        bool changed = false;
        for (std::uint32_t idx = 0; idx < order_count; ++idx) {
            std::uint32_t i = order[idx];
            if (!nodes[i].in_bus[0]) { path_latency[i] = 0; continue; }
            int32_t bi = bus_index(nodes[i].in_bus);
            std::uint32_t best = 0;
            for (std::uint32_t j = 0; j < node_count; ++j)
                if (bus_index(nodes[j].out_bus) == bi) {
                    std::uint32_t arrival = path_latency[j] + nodes[j].algo_latency;
                    if (arrival > best) best = arrival;
                }
            if (best > path_latency[i]) { path_latency[i] = best; changed = true; }
        }
        if (!changed) break;
    }
    // PDC: delay applied ONLY at the master sum point (nodes writing to master),
    // not at intermediate nodes (which would double-delay the signal).
    int32_t master_idx = bus_index("master");
    max_path_latency = 0;
    if (master_idx >= 0) {
        for (std::uint32_t i = 0; i < node_count; ++i)
            if (bus_index(nodes[i].out_bus) == master_idx) {
                std::uint32_t arrival = path_latency[i] + nodes[i].algo_latency;
                if (arrival > max_path_latency) max_path_latency = arrival;
            }
    }
    for (std::uint32_t i = 0; i < node_count; ++i) {
        std::uint32_t arrival = path_latency[i] + nodes[i].algo_latency;
        bool is_master_feeder = (master_idx >= 0 && bus_index(nodes[i].out_bus) == master_idx);
        nodes[i].pdc_delay = is_master_feeder ? (max_path_latency - arrival) : 0;
        if (nodes[i].pdc_delay > 0) {
            for (std::uint32_t c = 0; c < 2; ++c)
                nodes[i].pdc_ring[c] = (float*)std::calloc(nodes[i].pdc_delay, sizeof(float));
            nodes[i].pdc_wp = 0;
        }
    }
    for (std::uint32_t i = 0; i < node_count; ++i)
        if (nodes[i].kind == NodeKind::Instrument) {
            nodes[i].voice_pool_idx = i;
            for (auto& v : voice_pools[i]) v = Voice{};
        }
    valid = true;
    return true;
}

static inline float* bus_chan(BusBuffer& b, std::uint32_t c) { return b.data + (std::size_t)c * MAX_BLOCK; }

void CompiledGraphV2::process_block(std::uint64_t pos, std::uint32_t n, float* master_out) {
    std::uint32_t ch = channels;
    for (std::uint32_t b = 0; b < bus_count; ++b) {
        buses[b].written_this_block = false;
        for (std::uint32_t c = 0; c < buses[b].channels; ++c)
            std::memset(bus_chan(buses[b], c), 0, n * sizeof(float));
    }
    static thread_local float scratchL[MAX_BLOCK], scratchR[MAX_BLOCK];
    for (std::uint32_t idx = 0; idx < order_count; ++idx) {
        GraphNode& nd = nodes[order[idx]];
        float* inL = nullptr; float* inR = nullptr;
        if (nd.in_bus[0]) {
            int32_t bi = bus_index(nd.in_bus);
            if (bi >= 0) { inL = bus_chan(buses[bi], 0); inR = (ch >= 2) ? bus_chan(buses[bi], 1) : inL; }
        }
        float* outL = scratchL; float* outR = scratchR;
        std::memset(outL, 0, n * sizeof(float));
        std::memset(outR, 0, n * sizeof(float));

        switch (nd.kind) {
            case NodeKind::Oscillator: {
                float mono[256]; std::uint32_t done = 0;
                while (done < n) {
                    std::uint32_t chunk = std::min(n - done, (std::uint32_t)256);
                    nd.osc.render(mono, chunk);
                    for (std::uint32_t i = 0; i < chunk; ++i) { outL[done+i] = mono[i]; outR[done+i] = mono[i]; }
                    done += chunk;
                }
                break;
            }
            case NodeKind::Gain: {
                // process INPUT from in_bus (real wiring — AS-QA-003-04)
                // D4: gain/pan move to their targets with a per-sample ramp over this block
                float pl0, pr0, pl1, pr1;
                pan_gains(nd.gain.pan, ch, pl0, pr0, nd.pan_law_always);
                pan_gains(nd.pan_target, ch, pl1, pr1, nd.pan_law_always);
                const float L0 = nd.gain.gain_linear * pl0, R0 = nd.gain.gain_linear * pr0;
                const float L1 = nd.gain_target * pl1, R1 = nd.gain_target * pr1;
                if (L0 == L1 && R0 == R1) {
                    for (std::uint32_t i = 0; i < n; ++i) {
                        outL[i] = (inL ? inL[i] : 0.f) * L1;
                        outR[i] = (inR ? inR[i] : 0.f) * R1;
                    }
                } else {
                    const float inv = 1.0f / (float)n;
                    for (std::uint32_t i = 0; i < n; ++i) {
                        const float t = (float)(i + 1) * inv;
                        outL[i] = (inL ? inL[i] : 0.f) * (L0 + (L1 - L0) * t);
                        outR[i] = (inR ? inR[i] : 0.f) * (R0 + (R1 - R0) * t);
                    }
                }
                nd.gain.gain_linear = nd.gain_target;
                nd.gain.pan = nd.pan_target;
                break;
            }
            case NodeKind::Filter: {
                for (std::uint32_t i = 0; i < n; ++i) { outL[i] = inL ? inL[i] : 0.f; outR[i] = inR ? inR[i] : 0.f; }
                double a = std::exp(-2.0 * std::numbers::pi * nd.filter.cutoff / sample_rate);
                double s1 = nd.filter.s1, s2 = nd.filter.s2;
                for (std::uint32_t i = 0; i < n; ++i) {
                    s1 = (1.0 - a) * outL[i] + a * s1; outL[i] = (float)s1;
                    s2 = (1.0 - a) * outR[i] + a * s2; outR[i] = (float)s2;
                }
                nd.filter.s1 = s1; nd.filter.s2 = s2;
                break;
            }
            case NodeKind::Delay: {
                for (std::uint32_t i = 0; i < n; ++i) { outL[i] = inL ? inL[i] : 0.f; outR[i] = inR ? inR[i] : 0.f; }
                std::uint32_t d = nd.creative_latency;
                if (d > 0) {
                    for (std::uint32_t i = 0; i < n; ++i) {
                        float tl = nd.delay.ring[0][nd.delay.wp], tr = nd.delay.ring[1][nd.delay.wp];
                        nd.delay.ring[0][nd.delay.wp] = outL[i]; nd.delay.ring[1][nd.delay.wp] = outR[i];
                        outL[i] = tl; outR[i] = tr;
                        nd.delay.wp = (nd.delay.wp + 1) % d;
                    }
                }
                break;
            }
            case NodeKind::Instrument: {
                std::uint32_t vpi = nd.voice_pool_idx;
                auto& pool = voice_pools[vpi];
                auto& sched = midi_schedules[vpi];
                for (std::uint32_t e = 0; e < sched.count; ++e) {
                    if (sched.events[e].sample >= (std::uint32_t)pos + n) break;
                    if (sched.events[e].sample >= (std::uint32_t)pos) {
                        const MidiEvent& ev = sched.events[e].ev;
                        if (ev.kind == MidiKind::NoteOn && ev.data2 > 0) {
                            std::uint32_t slot = MAX_VOICES;
                            for (std::uint32_t v = 0; v < MAX_VOICES; ++v) if (!pool[v].active) { slot = v; break; }
                            if (slot == MAX_VOICES) slot = 0;
                            pool[slot] = Voice{};
                            pool[slot].active = true;
                            pool[slot].midi_note = ev.data1; pool[slot].channel = ev.channel;
                            pool[slot].freq = midi_to_freq(ev.data1); pool[slot].amp = ev.data2 / 127.0f;
                            pool[slot].phase = 0.0; pool[slot].stage = Voice::Stage::Attack; pool[slot].env = 0.0;
                        } else if (ev.kind == MidiKind::NoteOff) {
                            for (auto& v : pool)
                                if (v.active && v.midi_note == ev.data1 && v.channel == ev.channel
                                    && v.stage != Voice::Stage::Release && v.stage != Voice::Stage::Off)
                                    v.stage = Voice::Stage::Release;
                        }
                    }
                }
                double sr = sample_rate;
                double aS = 0.005 * sr, dS = 0.05 * sr, sLvl = 0.7, rS = 0.2 * sr;
                for (auto& v : pool) {
                    if (!v.active || v.stage == Voice::Stage::Off) continue;
                    for (std::uint32_t i = 0; i < n; ++i) {
                        if (v.stage == Voice::Stage::Attack) { v.env += 1.0/aS; if (v.env>=1.0){v.env=1.0;v.stage=Voice::Stage::Decay;} }
                        else if (v.stage == Voice::Stage::Decay) { v.env -= (1.0-sLvl)/dS; if (v.env<=sLvl){v.env=sLvl;v.stage=Voice::Stage::Sustain;} }
                        else if (v.stage == Voice::Stage::Sustain) { v.env = sLvl; }
                        else if (v.stage == Voice::Stage::Release) { v.env -= 1.0/rS; if (v.env<=0.0){v.env=0.0;v.stage=Voice::Stage::Off;v.active=false;} }
                        float s = (float)(v.amp * v.env * std::sin(v.phase));
                        outL[i] += s; outR[i] += s;
                        v.phase += 2.0 * std::numbers::pi * v.freq / sr;
                        if (v.phase > 2.0*std::numbers::pi) v.phase -= 2.0*std::numbers::pi;
                    }
                }
                break;
            }
            case NodeKind::AudioClip: {
                if (nd.clip_data) {
                    for (std::uint32_t i = 0; i < n; ++i) {
                        std::uint64_t abs_s = pos + i;
                        if (abs_s < nd.clip_start || abs_s >= (std::uint64_t)nd.clip_start + nd.clip_length) continue;
                        std::uint32_t src_idx = (std::uint32_t)(abs_s - nd.clip_start);
                        if (src_idx >= nd.clip_frames) continue;
                        outL[i] = nd.clip_data[src_idx] * nd.gain.gain_linear;
                        outR[i] = (nd.clip_ch >= 2) ? nd.clip_data[nd.clip_frames + src_idx] * nd.gain.gain_linear : outL[i];
                    }
                }
                break;
            }
            case NodeKind::Input: {
                // AS6R-05/6B/6D: copy the engine's interleaved input buffer to
                // outL/outR so a passthrough/capture graph routes input -> output.
                const float* ip = input_ptr;
                if (ip) {
                    for (std::uint32_t i = 0; i < n; ++i) {
                        outL[i] = ip[i * ch];
                        outR[i] = (ch >= 2) ? ip[i * ch + 1] : outL[i];
                    }
                }
                break;
            }
            case NodeKind::Sink: break;
        }
        if (nd.pdc_delay > 0 && nd.pdc_ring[0]) {
            std::uint32_t d = nd.pdc_delay;
            for (std::uint32_t i = 0; i < n; ++i) {
                float tl = nd.pdc_ring[0][nd.pdc_wp], tr = nd.pdc_ring[1][nd.pdc_wp];
                nd.pdc_ring[0][nd.pdc_wp] = outL[i]; nd.pdc_ring[1][nd.pdc_wp] = outR[i];
                outL[i] = tl; outR[i] = tr;
                nd.pdc_wp = (nd.pdc_wp + 1) % d;
            }
        }
        int32_t obi = bus_index(nd.out_bus);
        if (obi >= 0) {
            float* bl = bus_chan(buses[obi], 0);
            float* br = (ch >= 2) ? bus_chan(buses[obi], 1) : nullptr;
            float sg = nd.send_gain;
            for (std::uint32_t i = 0; i < n; ++i) { bl[i] += outL[i] * sg; if (br) br[i] += outR[i] * sg; }
            buses[obi].written_this_block = true;
        }
    }
    int32_t mi = bus_index("master");
    if (mi >= 0) {
        float* ml = bus_chan(buses[mi], 0);
        float* mr = (ch >= 2) ? bus_chan(buses[mi], 1) : nullptr;
        for (std::uint32_t i = 0; i < n; ++i) {
            master_out[i * ch] = ml[i];
            if (ch >= 2) master_out[i * ch + 1] = mr ? mr[i] : ml[i];
            for (std::uint32_t c = 2; c < ch; ++c) master_out[i * ch + c] = 0.0f;
        }
    } else {
        std::memset(master_out, 0, (std::size_t)n * ch * sizeof(float));
    }
    dkpas::RTInstrument::instance().record_block();
}

void CompiledGraphV2::reset_runtime_state() {
    // AS4R-03: called by the engine seek command at a block boundary (by the
    // callback thread, between blocks) so it never races process_block. Clears
    // all mutable DSP state so playback resumes deterministically from the new
    // position. No allocation.
    for (std::uint32_t i = 0; i < node_count; ++i) {
        GraphNode& nd = nodes[i];
        if (nd.pdc_delay > 0) {
            if (nd.pdc_ring[0]) std::memset(nd.pdc_ring[0], 0, nd.pdc_delay * sizeof(float));
            if (nd.pdc_ring[1]) std::memset(nd.pdc_ring[1], 0, nd.pdc_delay * sizeof(float));
            nd.pdc_wp = 0;
        }
        nd.filter.s1 = nd.filter.s2 = 0.0;
        if (nd.kind == NodeKind::Delay) nd.delay.reset();
        if (nd.kind == NodeKind::Oscillator) nd.osc.reset();
        if (nd.kind == NodeKind::Instrument) {
            for (auto& v : voice_pools[nd.voice_pool_idx]) v = Voice{};
        }
    }
    for (std::uint32_t b = 0; b < bus_count; ++b) buses[b].written_this_block = false;
}

} // namespace dkpas
