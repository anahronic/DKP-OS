// core/graph.cpp v3 (DKP-DEV-011-R1, R1-ENG) — mixing graph: buses, topological order, PDC at every merge
// point and sidechain, sample-accurate automation, scheduled MIDI. No allocation in process_block.
#include "dkpas/graph.h"
#include "dkpas/rt_guard.h"
#include "live.h"
#include "dkpas/processors.h"
#include <algorithm>
#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace dkpas {

std::uint64_t node_key(const char* id) {
    std::uint64_t h = 1469598103934665603ULL;
    for (; id && *id; ++id) { h ^= (unsigned char)*id; h *= 1099511628211ULL; }
    return h;
}

// ---------------- tempo map ----------------
const TempoSeg& TempoMap::seg_at(std::int64_t sample) const {
    std::size_t lo = 0, hi = segs.size();
    while (hi - lo > 1) {
        std::size_t mid = (lo + hi) / 2;
        if (segs[mid].sample <= sample) lo = mid; else hi = mid;
    }
    return segs[lo];
}

double TempoMap::beat_at(std::int64_t sample) const {
    const TempoSeg& s = seg_at(sample);
    return s.beat + (double)(sample - s.sample) * s.bpm / (60.0 * sr);
}

std::int64_t TempoMap::sample_at(double beat) const {
    std::size_t i = 0;
    while (i + 1 < segs.size() && segs[i + 1].beat <= beat) ++i;
    const TempoSeg& s = segs[i];
    return s.sample + (std::int64_t)std::llround((beat - s.beat) * 60.0 * sr / s.bpm);
}

double TempoMap::beats_per_bar(std::int64_t sample) const {
    const TempoSeg& s = seg_at(sample);
    return (double)s.num * 4.0 / (double)s.den;
}

std::int64_t TempoMap::next_boundary(std::int64_t from, double quant) const {
    if (quant == 0.0) return from;
    const TempoSeg& s = seg_at(from);
    double b = beat_at(from);
    double step;
    double origin;
    if (quant < 0.0) {                       // bars
        step = beats_per_bar(from) * (-quant);
        origin = s.bar_beat;
    } else {                                 // beats (fractions allowed)
        step = quant;
        origin = s.bar_beat;
    }
    double k = std::ceil((b - origin) / step - 1e-9);
    double target = origin + k * step;
    std::int64_t smp = sample_at(target);
    if (smp < from) smp = from;
    return smp;
}

// ---------------- automation ----------------
void AutoLane::seek(std::int64_t pos) {
    std::uint32_t lo = 0, hi = (std::uint32_t)pts.size();
    while (lo < hi) {                        // first point with pos > p
        std::uint32_t mid = (lo + hi) / 2;
        if (pts[mid].pos <= pos) lo = mid + 1; else hi = mid;
    }
    cursor = lo;                             // pts[cursor-1] <= pos < pts[cursor]
}

void AutoLane::render(std::int64_t pos, std::uint32_t n, float* out) {
    const std::uint32_t np = (std::uint32_t)pts.size();
    if (np == 0) { std::fill(out, out + n, 0.0f); return; }
    if (cursor > np || (cursor > 0 && pts[cursor - 1].pos > pos) || (cursor < np && pts[cursor].pos <= pos)) seek(pos);
    std::uint32_t i = 0;
    while (i < n) {
        const std::int64_t p = pos + i;
        while (cursor < np && pts[cursor].pos <= p) ++cursor;
        if (cursor == 0) {                   // before the first point: hold its value
            std::int64_t until = pts[0].pos;
            std::uint32_t m = (std::uint32_t)std::min<std::int64_t>((std::int64_t)n - i, until - p);
            std::fill(out + i, out + i + m, pts[0].value);
            i += m;
            continue;
        }
        if (cursor == np) {                  // after the last point
            std::fill(out + i, out + n, pts[np - 1].value);
            return;
        }
        const AutoPoint& a = pts[cursor - 1];
        const AutoPoint& b = pts[cursor];
        std::uint32_t m = (std::uint32_t)std::min<std::int64_t>((std::int64_t)n - i, b.pos - p);
        if (a.shape == AUTO_STEP || b.pos == a.pos) {
            std::fill(out + i, out + i + m, a.value);
        } else if (a.shape == AUTO_LINEAR_DB && a.value > 0.0f && b.value > 0.0f) {
            const double la = std::log(a.value), lb = std::log(b.value), span = (double)(b.pos - a.pos);
            for (std::uint32_t k = 0; k < m; ++k)
                out[i + k] = (float)std::exp(la + (lb - la) * (double)(p + k - a.pos) / span);
        } else {
            const double span = (double)(b.pos - a.pos);
            for (std::uint32_t k = 0; k < m; ++k)
                out[i + k] = (float)((double)a.value + ((double)b.value - a.value) * (double)(p + k - a.pos) / span);
        }
        i += m;
    }
}

// ---------------- delay line ----------------
void DelayLine::init(std::uint32_t channels, std::uint32_t delay) {
    ch = channels; len = delay; wp = 0;
    buf.assign((std::size_t)channels * (delay ? delay : 1), 0.0f);
}
void DelayLine::clear() { std::fill(buf.begin(), buf.end(), 0.0f); wp = 0; }
void DelayLine::process(float* const* io, std::uint32_t n) {
    if (len == 0) return;
    for (std::uint32_t c = 0; c < ch; ++c) {
        float* ring = buf.data() + (std::size_t)c * len;
        float* x = io[c];
        std::uint32_t w = wp;
        for (std::uint32_t i = 0; i < n; ++i) {
            float t = ring[w];
            ring[w] = x[i];
            x[i] = t;
            if (++w == len) w = 0;
        }
    }
    wp = (std::uint32_t)(((std::uint64_t)wp + n) % len);
}

// ---------------- graph ----------------
bool Graph::fail(const char* fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    std::vsnprintf(error, sizeof(error), fmt, ap);
    va_end(ap);
    valid = false;
    return false;
}

std::int32_t Graph::add_node(const char* id, const char* type, const char* in_bus, const char* out_bus,
                             std::unique_ptr<Processor> proc) {
    if (!id || !id[0] || std::strlen(id) > 200) { fail("invalid node id"); return -1; }
    if (nodes.size() >= MAX_NODES) { fail("too many nodes"); return -1; }
    if (!proc) { fail("node %s: unknown type %s", id, type ? type : "?"); return -1; }
    if (find(id) >= 0) { fail("duplicate node id %s", id); return -1; }
    Node n;
    n.id = id;
    n.key = node_key(id);
    n.type = type ? type : "";
    n.in_name = in_bus ? in_bus : "";
    n.out_name = (out_bus && out_bus[0]) ? out_bus : "master";
    n.proc = std::move(proc);
    nodes.push_back(std::move(n));
    return (std::int32_t)nodes.size() - 1;
}

std::int32_t Graph::find(const char* id) const {
    if (!id) return -1;
    for (std::size_t i = 0; i < nodes.size(); ++i)
        if (nodes[i].id == id) return (std::int32_t)i;
    return -1;
}

std::int32_t Graph::find_key(std::uint64_t key) const {
    auto it = std::lower_bound(key_index.begin(), key_index.end(), std::make_pair(key, 0u),
                               [](const std::pair<std::uint64_t, std::uint32_t>& a,
                                  const std::pair<std::uint64_t, std::uint32_t>& b) { return a.first < b.first; });
    if (it != key_index.end() && it->first == key) return (std::int32_t)it->second;
    return -1;
}

static std::int32_t bus_of(std::vector<Bus>& buses, const std::string& name, std::uint32_t ch, bool create) {
    if (name.empty()) return -1;
    for (std::size_t i = 0; i < buses.size(); ++i)
        if (buses[i].name == name) return (std::int32_t)i;
    if (!create) return -1;
    Bus b;
    b.name = name;
    b.channels = ch;
    buses.push_back(std::move(b));
    return (std::int32_t)buses.size() - 1;
}

bool Graph::prepare() {
    if (engine_owned.load()) return fail("graph already owned by an engine");
    if (channels == 0 || channels > MAX_CHANNELS) return fail("invalid channel count");
    if (block_size == 0 || block_size > MAX_BLOCK) return fail("invalid block size");
    buses.clear();
    master_bus = bus_of(buses, "master", channels, true);
    // every bus that is written by a node exists; a bus that is only read must be written by someone
    for (auto& n : nodes) {
        n.out_bus = bus_of(buses, n.out_name, channels, true);
        n.aux_bus.clear();
        for (auto& a : n.aux_names) n.aux_bus.push_back(bus_of(buses, a, channels, true));
    }
    for (auto& n : nodes) {
        n.in_bus = bus_of(buses, n.in_name, channels, false);
        if (!n.in_name.empty() && n.in_bus < 0) return fail("node %s: unknown in_bus %s", n.id.c_str(), n.in_name.c_str());
        n.sc_bus = bus_of(buses, n.sc_name, channels, false);
        if (!n.sc_name.empty() && n.sc_bus < 0) return fail("node %s: unknown sidechain bus %s", n.id.c_str(), n.sc_name.c_str());
        if (n.in_bus >= 0 && n.in_bus == n.out_bus) return fail("node %s: reads and writes bus %s", n.id.c_str(), n.in_name.c_str());
    }
    if (buses.size() > MAX_BUSES) return fail("too many buses");
    // topological order (Kahn): a node depends on every writer of its input and sidechain buses
    const std::size_t N = nodes.size();
    std::vector<std::vector<std::uint32_t>> writers(buses.size());
    for (std::uint32_t i = 0; i < N; ++i) {
        writers[nodes[i].out_bus].push_back(i);
        for (auto b : nodes[i].aux_bus) writers[b].push_back(i);
    }
    std::vector<std::uint32_t> indeg(N, 0);
    std::vector<std::vector<std::uint32_t>> succ(N);
    for (std::uint32_t i = 0; i < N; ++i) {
        for (std::int32_t b : {nodes[i].in_bus, nodes[i].sc_bus}) {
            if (b < 0) continue;
            for (auto w : writers[b]) { succ[w].push_back(i); ++indeg[i]; }
        }
    }
    order.clear();
    std::vector<std::uint32_t> ready;
    for (std::uint32_t i = 0; i < N; ++i) if (indeg[i] == 0) ready.push_back(i);
    std::size_t head = 0;
    while (head < ready.size()) {
        std::uint32_t i = ready[head++];
        order.push_back(i);
        for (auto s : succ[i]) if (--indeg[s] == 0) ready.push_back(s);
    }
    if (order.size() != N) return fail("routing cycle (%u nodes in a feedback loop)", (unsigned)(N - order.size()));
    // R1-E: Live roles (launcher audio, arrangement gate, MIDI destination of session clips)
    for (auto& nd : nodes) nd.live_audio = nd.live_gate = nd.live_midi = -1;
    for (std::size_t i = 0; i < live.size(); ++i) {
        LiveTrackDef& d = live[i];
        d.audio_node = d.audio_id.empty() ? -1 : find(d.audio_id.c_str());
        d.midi_node = d.midi_id.empty() ? -1 : find(d.midi_id.c_str());
        d.gate_node = d.gate_id.empty() ? -1 : find(d.gate_id.c_str());
        if ((!d.audio_id.empty() && d.audio_node < 0) || (!d.midi_id.empty() && d.midi_node < 0) ||
            (!d.gate_id.empty() && d.gate_node < 0))
            return fail("live track %s: unknown node", d.id.c_str());
        if (d.audio_node >= 0) {
            if (nodes[d.audio_node].type != "launcher" || nodes[d.audio_node].live_audio >= 0)
                return fail("live track %s: %s is not a free launcher node", d.id.c_str(), d.audio_id.c_str());
            nodes[d.audio_node].live_audio = (std::int32_t)i;
        }
        if (d.midi_node >= 0) {
            if (!nodes[d.midi_node].proc->wants_midi() || nodes[d.midi_node].live_midi >= 0)
                return fail("live track %s: %s does not take MIDI", d.id.c_str(), d.midi_id.c_str());
            nodes[d.midi_node].live_midi = (std::int32_t)i;
        }
        if (d.gate_node >= 0) {
            if (nodes[d.gate_node].live_gate >= 0) return fail("live track %s: gate node shared", d.id.c_str());
            nodes[d.gate_node].live_gate = (std::int32_t)i;
        }
        for (auto& s : d.slots)
            if (s.valid && s.midi && d.midi_node < 0) return fail("live track %s: MIDI slot without an instrument", d.id.c_str());
            else if (s.valid && !s.midi && d.audio_node < 0) return fail("live track %s: audio slot without a launcher", d.id.c_str());
        d.rt = 0xffffffffu;
    }
    // processors
    for (auto& n : nodes)
        if (!n.proc->prepare(sample_rate, MAX_BLOCK, channels)) return fail("node %s: prepare failed", n.id.c_str());
    for (auto& n : nodes) n.loudness = dynamic_cast<LoudnessHost*>(n.proc.get()) != nullptr;
    // PDC: arrival latencies in topological order
    for (auto& b : buses) b.latency = 0;
    std::vector<bool> bus_done(buses.size(), false);
    for (auto i : order) {
        Node& n = nodes[i];
        std::uint32_t lin = n.in_bus >= 0 ? buses[n.in_bus].latency : 0;
        std::uint32_t lsc = n.sc_bus >= 0 ? buses[n.sc_bus].latency : 0;
        std::uint32_t eff = std::max(lin, lsc);
        n.in_comp = eff - lin;
        n.sc_comp = eff - lsc;
        n.in_lat = eff;
        std::uint32_t L = n.proc->latency();
        if (L > MAX_LATENCY) return fail("node %s: latency %u too large", n.id.c_str(), L);
        n.out_lat = eff + L;
        // writers are processed before readers, so a bus latency is final once all its writers are visited
        auto bump = [&](std::int32_t b) { if (n.out_lat > buses[b].latency) buses[b].latency = n.out_lat; };
        bump(n.out_bus);
        for (auto b : n.aux_bus) bump(b);
    }
    for (auto& n : nodes) {
        n.pdc = buses[n.out_bus].latency - n.out_lat;
        n.pdc_line.init(channels, n.pdc);
        n.in_line.init(channels, n.in_comp);
        n.sc_line.init(channels, n.sc_comp);
        n.aux_lines.clear();
        for (auto b : n.aux_bus) { DelayLine d; d.init(channels, buses[b].latency - n.out_lat); n.aux_lines.push_back(std::move(d)); }
        n.sched_cursor = 0;
        for (auto& l : n.lanes) { if (l.pts.empty()) return fail("node %s: empty automation lane", n.id.c_str()); l.seek(0); }
    }
    total_latency = buses[master_bus].latency;
    for (auto& b : buses) {
        b.data.assign((std::size_t)b.channels * MAX_BLOCK, 0.0f);
        for (std::uint32_t c = 0; c < b.channels; ++c) b.ptr[c] = b.data.data() + (std::size_t)c * MAX_BLOCK;
    }
    std::size_t max_aux = 0;
    for (auto& n : nodes) max_aux = std::max(max_aux, n.aux_bus.size());
    if (max_aux > MAX_AUX_OUT) return fail("too many aux outputs");
    scratch.assign((std::size_t)channels * MAX_BLOCK * (3 + max_aux), 0.0f);
    for (std::uint32_t c = 0; c < channels; ++c) {
        s_out[c] = scratch.data() + (std::size_t)c * MAX_BLOCK;
        s_in[c] = scratch.data() + (std::size_t)(channels + c) * MAX_BLOCK;
        s_sc[c] = scratch.data() + (std::size_t)(2 * channels + c) * MAX_BLOCK;
    }
    s_aux.assign(max_aux, {});
    s_aux_ptr.assign(max_aux, nullptr);
    for (std::size_t k = 0; k < max_aux; ++k)
        for (std::uint32_t c = 0; c < channels; ++c)
            s_aux[k][c] = scratch.data() + (std::size_t)((3 + k) * channels + c) * MAX_BLOCK;
    autom_buf.assign((std::size_t)MAX_PARAMS * MAX_BLOCK, 0.0f);
    key_index.clear();
    for (std::uint32_t i = 0; i < N; ++i) key_index.emplace_back(nodes[i].key, i);
    std::sort(key_index.begin(), key_index.end());
    for (std::size_t i = 1; i < key_index.size(); ++i)
        if (key_index[i].first == key_index[i - 1].first) return fail("node id hash collision");
    if (tempo.segs.empty()) tempo.segs.push_back(TempoSeg{});
    tempo.segs.reserve(tempo.segs.size() + 1024);     // R1-E: live tempo changes never allocate on the audio thread
    tempo.sr = sample_rate;
    valid = true;
    error[0] = 0;
    return true;
}

void Graph::reposition(std::int64_t pos) {
    for (auto& n : nodes) {
        for (auto& l : n.lanes) l.seek(pos);
        // schedule cursor: first event at or after pos
        auto it = std::lower_bound(n.schedule.begin(), n.schedule.end(), pos,
                                   [](const ScheduledMidi& a, std::int64_t p) { return a.sample < p; });
        n.sched_cursor = (std::uint32_t)(it - n.schedule.begin());
        n.proc->reposition(pos);
    }
}

void Graph::reset_runtime_state() {
    for (auto& n : nodes) {
        n.pdc_line.clear();
        n.in_line.clear();
        n.sc_line.clear();
        for (auto& d : n.aux_lines) d.clear();
        n.proc->reset();
        n.n_live = 0;
    }
}

void Graph::process_block(std::int64_t pos, std::uint32_t n, float* master_out) {
    const std::uint32_t ch = channels;
    for (auto& b : buses)
        for (std::uint32_t c = 0; c < b.channels; ++c) std::memset(b.ptr[c], 0, n * sizeof(float));
    if (!live.empty()) live_begin_block(*this, pos, n);   // R1-E: session segments of this block
    for (auto oi : order) {
        Node& nd = nodes[oi];
        ProcessContext ctx;
        ctx.pos = pos; ctx.n = n; ctx.channels = ch; ctx.sr = sample_rate; ctx.graph = this; ctx.playing = playing;
        ctx.offline = offline;
        ctx.engine_in = input_ptr; ctx.engine_in_ch = input_channels;
        for (std::uint32_t c = 0; c < ch; ++c) std::memset(s_out[c], 0, n * sizeof(float));
        if (nd.in_bus >= 0) {
            if (nd.in_comp) {
                for (std::uint32_t c = 0; c < ch; ++c) std::memcpy(s_in[c], buses[nd.in_bus].ptr[c], n * sizeof(float));
                nd.in_line.process(s_in.data(), n);
                ctx.in = s_in.data();
            } else {
                ctx.in = buses[nd.in_bus].ptr.data();
            }
        }
        if (nd.sc_bus >= 0) {
            if (nd.sc_comp) {
                for (std::uint32_t c = 0; c < ch; ++c) std::memcpy(s_sc[c], buses[nd.sc_bus].ptr[c], n * sizeof(float));
                nd.sc_line.process(s_sc.data(), n);
                ctx.sc = s_sc.data();
            } else {
                ctx.sc = buses[nd.sc_bus].ptr.data();
            }
        }
        ctx.out = s_out.data();
        const std::size_t na = nd.aux_bus.size();
        for (std::size_t k = 0; k < na; ++k) {
            for (std::uint32_t c = 0; c < ch; ++c) std::memset(s_aux[k][c], 0, n * sizeof(float));
            s_aux_ptr[k] = s_aux[k].data();
        }
        ctx.aux = na ? s_aux_ptr.data() : nullptr;
        ctx.n_aux = (std::uint32_t)na;
        // automation: sample-accurate values for every automated, non-overridden parameter
        bool any_auto = false;
        for (std::size_t l = 0; l < nd.lanes.size(); ++l) {
            AutoLane& lane = nd.lanes[l];
            if (lane.param >= MAX_PARAMS) continue;
            if (lane.overridden.load(std::memory_order_relaxed)) { s_autom[lane.param] = nullptr; continue; }
            float* buf = autom_buf.data() + (std::size_t)lane.param * MAX_BLOCK;
            lane.render(pos, n, buf);
            s_autom[lane.param] = buf;
            any_auto = true;
        }
        ctx.autom = any_auto ? s_autom.data() : nullptr;
        // MIDI: scheduled events in [pos, pos+n) plus live events, offsets relative to the block
        std::uint32_t ne = 0;
        const ScheduledMidi* evp = s_events.data();
        if (nd.proc->wants_midi()) {
            const std::int64_t end = pos + n;
            const LiveTrackDef* ld = nd.live_midi >= 0 ? &live[nd.live_midi] : nullptr;
            if (panic_block) {                              // R1-E: emergency all-notes-off
                s_events[ne].sample = 0;
                s_events[ne].ev = MidiEvent{};
                s_events[ne].ev.sample = 0;
                s_events[ne].ev.kind = MidiKind::AllNotesOff;
                ++ne;
            }
            std::uint32_t cur = nd.sched_cursor;
            const std::uint32_t total = (std::uint32_t)nd.schedule.size();
            if (cur > total || (cur > 0 && nd.schedule[cur - 1].sample >= pos) ||
                (cur < total && nd.schedule[cur].sample < pos)) {
                auto it = std::lower_bound(nd.schedule.begin(), nd.schedule.end(), pos,
                                           [](const ScheduledMidi& a, std::int64_t p) { return a.sample < p; });
                cur = (std::uint32_t)(it - nd.schedule.begin());
            }
            std::uint32_t li = 0;
            while ((cur < total && nd.schedule[cur].sample < end) || li < nd.n_live) {
                bool take_live = li < nd.n_live &&
                                 (cur >= total || nd.schedule[cur].sample >= end ||
                                  nd.live[li].sample <= nd.schedule[cur].sample - pos);
                if (ne >= MAX_BLOCK_EVENTS) {      // bounded: drop the rest of the block (never note-offs first)
                    if (take_live) ++li; else ++cur;
                    continue;
                }
                if (take_live) {
                    s_events[ne] = nd.live[li++];
                } else {
                    s_events[ne] = nd.schedule[cur++];
                    s_events[ne].sample -= pos;
                    // R1-E: arrangement events are silent where the session owns the track
                    if (ld && live_owned(*ld, pos + s_events[ne].sample)) continue;
                }
                ++ne;
            }
            nd.sched_cursor = cur;
            nd.n_live = 0;
            if (ld && ld->nmev) {                           // merge the session's events (first at equal offsets)
                std::uint32_t i = 0, j = 0, m = 0;
                while ((i < ne || j < ld->nmev) && m < MAX_BLOCK_EVENTS) {
                    if (j < ld->nmev && (i >= ne || ld->mev[j].sample <= s_events[i].sample)) s_events2[m++] = ld->mev[j++];
                    else s_events2[m++] = s_events[i++];
                }
                evp = s_events2.data();
                ne = m;
            }
        }
        ctx.events = evp;
        ctx.n_events = ne;
        nd.proc->process(ctx);
        if (nd.live_audio >= 0) live_render_audio(*this, live[nd.live_audio], pos, n, s_out.data(), ch);
        if (nd.live_gate >= 0) live_gate(live[nd.live_gate], pos, n, s_out.data(), ch);
        for (auto& lane : nd.lanes) if (lane.param < MAX_PARAMS) s_autom[lane.param] = nullptr;
        if (nd.pdc) nd.pdc_line.process(s_out.data(), n);
        Bus& ob = buses[nd.out_bus];
        for (std::uint32_t c = 0; c < ch; ++c) {
            float* d = ob.ptr[c];
            const float* s = s_out[c];
            for (std::uint32_t i = 0; i < n; ++i) d[i] += s[i];
        }
        for (std::size_t k = 0; k < na; ++k) {
            nd.aux_lines[k].process(s_aux[k].data(), n);
            Bus& ab = buses[nd.aux_bus[k]];
            for (std::uint32_t c = 0; c < ch; ++c) {
                float* d = ab.ptr[c];
                const float* s = s_aux[k][c];
                for (std::uint32_t i = 0; i < n; ++i) d[i] += s[i];
            }
        }
    }
    panic_block = false;
    Bus& m = buses[master_bus];
    for (std::uint32_t i = 0; i < n; ++i)
        for (std::uint32_t c = 0; c < ch; ++c) master_out[(std::size_t)i * ch + c] = m.ptr[c][i];
    RTInstrument::instance().record_block();
}

} // namespace dkpas
