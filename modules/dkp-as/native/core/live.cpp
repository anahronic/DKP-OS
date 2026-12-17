// core/live.cpp — Live session: quantised launch, scenes, follow actions, ownership of tracks by the session,
// declick, tempo changes, event log (DKP-DEV-011-R1, stage E). RT-safe: no allocation, lock or I/O on the audio
// thread (fixed arrays; vectors are only read or modified within their reserved capacity).
#include "live.h"
#include <algorithm>
#include <bit>
#include <cmath>
#include <limits>
#include <numbers>

namespace dkpas {

static constexpr std::int64_t NEVER = std::numeric_limits<std::int64_t>::max();

// ---------------- tempo map: live change ----------------
bool TempoMap::change_at(std::int64_t at, double bpm) {
    if (!(bpm >= 1.0 && bpm <= 999.0) || at < 0 || segs.empty()) return false;
    const TempoSeg cur = seg_at(at);
    const double b = beat_at(at);
    while (segs.size() > 1 && segs.back().sample >= at) segs.pop_back();
    if (segs.back().sample >= at) {                    // the first segment starts here: replace it
        segs.back() = TempoSeg{at, b, bpm, cur.num, cur.den, cur.bar_beat};
        return true;
    }
    if (segs.size() >= segs.capacity()) return false;  // never allocate on the audio thread
    segs.push_back(TempoSeg{at, b, bpm, cur.num, cur.den, cur.bar_beat});
    return true;
}

// ---------------- runtime ----------------
LiveTrackRT* LiveRuntime::get(std::uint64_t key, bool create) {
    for (std::uint32_t i = 0; i < n; ++i) if (t[i].key == key) return &t[i];
    if (!create || n >= t.size() || key == 0) return nullptr;
    t[n] = LiveTrackRT{};
    t[n].key = key;
    return &t[n++];
}

void LiveRuntime::log(std::uint32_t kind, std::uint64_t key, std::int32_t slot, std::int64_t sample, double beat,
                      std::uint64_t seq, std::uint32_t fade) {
    LiveEvt e;
    e.kind = kind; e.key = key; e.slot = slot; e.sample = sample; e.beat = beat; e.seq = seq; e.fade = fade;
    if (!evts.push(e)) evt_dropped.fetch_add(1, std::memory_order_relaxed);
}

static LiveTrackDef* find_def(Graph& g, std::uint64_t key) {
    for (auto& d : g.live) if (d.key == key) return &d;
    return nullptr;
}

static void resolve(Graph& g, LiveRuntime& rt) {
    for (auto& d : g.live) {
        LiveTrackRT* r = rt.get(d.key, true);
        d.rt = r ? (std::uint32_t)(r - rt.t.data()) : 0xffffffffu;
    }
}

static LiveTrackRT* rt_of(LiveRuntime* rt, const LiveTrackDef& d) {
    if (!rt || d.rt >= rt->n || rt->t[d.rt].key != d.key) return nullptr;
    return &rt->t[d.rt];
}

// ---------------- MIDI helpers ----------------
static inline void note_track(LiveTrackRT& r, const MidiEvent& e) {
    const std::uint64_t bit = 1ull << (e.data1 & 63);
    std::uint64_t& w = r.notes[e.channel & 15][(e.data1 >> 6) & 1];
    if (e.kind == MidiKind::NoteOn && e.data2 > 0) w |= bit;
    else if (e.kind == MidiKind::NoteOff || (e.kind == MidiKind::NoteOn && e.data2 == 0)) w &= ~bit;
}

static void push_mev(LiveTrackDef& d, LiveRuntime& rt, std::int64_t off, const MidiEvent& ev) {
    if (d.nmev >= LIVE_MAX_BLOCK_EVENTS) { d.mev_dropped++; rt.mev_dropped.fetch_add(1, std::memory_order_relaxed); return; }
    if (d.nmev && off < d.mev[d.nmev - 1].sample) off = d.mev[d.nmev - 1].sample;   // keep the block sorted
    ScheduledMidi sm;
    sm.sample = off;
    sm.ev = ev;
    sm.ev.sample = off;
    d.mev[d.nmev++] = sm;
}

static void notes_off(LiveTrackDef& d, LiveTrackRT& r, LiveRuntime& rt, std::int64_t off) {
    for (std::uint8_t c = 0; c < 16; ++c)
        for (std::uint8_t w = 0; w < 2; ++w) {
            std::uint64_t bits = r.notes[c][w];
            while (bits && d.midi_node >= 0) {
                const int k = std::countr_zero(bits);
                MidiEvent e;
                e.kind = MidiKind::NoteOff; e.channel = c; e.data1 = (std::uint8_t)(w * 64 + k); e.data2 = 0;
                push_mev(d, rt, off, e);
                bits &= bits - 1;
            }
            r.notes[c][w] = 0;
        }
}

// ---------------- clip helpers ----------------
static inline bool audio_loops(const LiveSlot& s) { return s.loop && s.loop_end > s.loop_start; }
static inline bool midi_loops(const LiveSlot& s) { return s.loop && s.loop_end_b > s.loop_start_b; }

// clip position for `el` samples of playback; false once a one-shot clip has ended
static inline bool audio_pos(const LiveSlot& s, std::int64_t el, std::uint64_t& p) {
    if (el < 0) return false;
    std::uint64_t q = s.start + (std::uint64_t)el;
    if (audio_loops(s)) {
        if (q >= s.loop_end) q = s.loop_start + (q - s.loop_end) % (s.loop_end - s.loop_start);
    } else if (q >= s.len) {
        return false;
    }
    p = q;
    return true;
}

static std::int64_t natural_end(const Graph& g, const LiveTrackDef& d, const LiveTrackRT& r) {
    if (r.playing < 0) return NEVER;
    if ((std::size_t)r.playing >= d.slots.size() || !d.slots[r.playing].valid) return r.start;   // slot removed
    const LiveSlot& s = d.slots[r.playing];
    if (s.midi) return midi_loops(s) ? NEVER : g.tempo.sample_at(r.start_beat + (s.len_b - s.start_b));
    return audio_loops(s) ? NEVER : r.start + (std::int64_t)(s.len - s.start);
}

static std::uint64_t next_rand(LiveRuntime& rt) {
    rt.rng ^= rt.rng << 13; rt.rng ^= rt.rng >> 7; rt.rng ^= rt.rng << 17;
    return rt.rng;
}

static std::int32_t follow_target(const LiveTrackDef& d, std::int32_t cur, std::uint8_t action, LiveRuntime& rt) {
    const std::int32_t n = (std::int32_t)d.slots.size();
    auto valid = [&](std::int32_t i) { return i >= 0 && i < n && d.slots[i].valid; };
    switch (action) {
    case FOLLOW_AGAIN: return cur;
    case FOLLOW_NEXT: for (std::int32_t k = 1; k <= n; ++k) if (valid((cur + k) % n)) return (cur + k) % n; return cur;
    case FOLLOW_PREV: for (std::int32_t k = 1; k <= n; ++k) if (valid((cur - k + n) % n)) return (cur - k + n) % n; return cur;
    case FOLLOW_FIRST: for (std::int32_t i = 0; i < n; ++i) if (valid(i)) return i; return cur;
    case FOLLOW_LAST: for (std::int32_t i = n - 1; i >= 0; --i) if (valid(i)) return i; return cur;
    case FOLLOW_ANY:
    case FOLLOW_OTHER: {
        std::int32_t cnt = 0;
        for (std::int32_t i = 0; i < n; ++i) if (valid(i) && !(action == FOLLOW_OTHER && i == cur)) ++cnt;
        if (cnt == 0) return cur;
        std::int32_t pick = (std::int32_t)(next_rand(rt) % (std::uint64_t)cnt);
        for (std::int32_t i = 0; i < n; ++i)
            if (valid(i) && !(action == FOLLOW_OTHER && i == cur) && pick-- == 0) return i;
        return cur;
    }
    default: return cur;
    }
}

static void schedule_follow(const Graph& g, const LiveTrackDef& d, LiveTrackRT& r, LiveRuntime& rt) {
    if (r.playing < 0 || (std::size_t)r.playing >= d.slots.size()) return;
    const LiveSlot& s = d.slots[r.playing];
    if (s.follow == FOLLOW_NONE || !(s.follow_b > 0.0)) return;
    r.pend = s.follow == FOLLOW_STOP ? PEND_STOP : PEND_LAUNCH;
    r.pend_slot = s.follow == FOLLOW_STOP ? -1 : follow_target(d, r.playing, s.follow, rt);
    r.pend_at = g.tempo.sample_at(r.start_beat + s.follow_b);
    r.pend_quant = 0.0;
    r.pend_fade = rt.declick;
    r.pend_legato = false;
    r.pend_auto = true;
    r.pend_seq = 0;
}

// ---------------- commands (audio thread, block start) ----------------
static bool arrangement_audible(const LiveTrackDef* d, const LiveTrackRT& r) {
    return !r.owns && d && (d->gate_node >= 0 || d->midi_node >= 0);
}

static void requantize(Graph& g, LiveRuntime& rt, std::int64_t pos) {
    for (std::uint32_t i = 0; i < rt.n; ++i) {
        LiveTrackRT& r = rt.t[i];
        if (r.pend == PEND_NONE) continue;
        if (r.pend_auto) {
            const LiveTrackDef* d = find_def(g, r.key);
            if (d && r.playing >= 0 && (std::size_t)r.playing < d->slots.size())
                r.pend_at = std::max(pos, g.tempo.sample_at(r.start_beat + d->slots[r.playing].follow_b));
            else
                r.pend = PEND_NONE;
        } else if (r.pend_quant != 0.0) {
            r.pend_at = g.tempo.next_boundary(pos, r.pend_quant);
            r.pend_fade = (std::uint32_t)std::min<std::int64_t>(rt.declick, r.pend_at - pos);
        } else {
            r.pend_at = pos + r.pend_fade;
        }
    }
}

static void queue(LiveRuntime& rt, LiveTrackRT& r, std::uint8_t op, std::int32_t slot, std::int64_t at,
                  std::uint32_t fade, double quant, bool legato, std::uint64_t seq) {
    if (r.pend != PEND_NONE && !r.pend_auto) rt.log(LIVE_EV_CANCELLED, r.key, r.pend_slot, r.pend_at, 0.0, r.pend_seq);
    r.pend = op; r.pend_slot = slot; r.pend_at = at; r.pend_fade = fade; r.pend_quant = quant;
    r.pend_legato = legato; r.pend_auto = false; r.pend_seq = seq;
    rt.log(LIVE_EV_QUEUED, r.key, op == PEND_LAUNCH ? slot : (op == PEND_STOP ? -1 : -3), at, 0.0, seq, fade);
}

static void tempo_apply(Graph& g, LiveRuntime& rt, std::int64_t at, double bpm, std::uint64_t seq, std::int64_t pos) {
    // the project stores tempo changes in ticks: a live change lands on the tick grid, so the project and every
    // later graph put it on the same sample (quantised boundaries are on the grid already)
    if (g.tempo.ppq > 0.0) {
        const double q = g.tempo.ppq;
        double b = std::round(g.tempo.beat_at(at) * q) / q;
        std::int64_t s = g.tempo.sample_at(b);
        if (s < pos) { b += 1.0 / q; s = g.tempo.sample_at(b); }
        at = s;
    }
    if (!g.tempo.change_at(at, bpm)) { rt.log(LIVE_EV_FAILED, 0, -5, at, bpm, seq); return; }
    if (rt.n_tempo < rt.tempo.size()) rt.tempo[rt.n_tempo++] = {at, bpm};
    rt.log(LIVE_EV_TEMPO, 0, -1, at, bpm, seq);
    requantize(g, rt, pos);
}

static void apply_cmd(Graph& g, LiveRuntime& rt, const LiveCmd& c, std::int64_t pos) {
    const std::uint32_t D = rt.declick;
    // common launch time of an operation: immediate operations leave room for the declick fade
    auto boundary = [&](double q, bool fade_room, std::uint32_t& fade) -> std::int64_t {
        if (q == 0.0) { fade = fade_room ? D : 0; return pos + fade; }
        const std::int64_t at = g.tempo.next_boundary(pos, q);
        fade = (std::uint32_t)std::min<std::int64_t>(D, at - pos);
        return at;
    };
    switch (c.op) {
    case LIVE_OP_LAUNCH: {
        LiveTrackDef* d = find_def(g, c.key);
        LiveTrackRT* r = rt.get(c.key, true);
        if (!r || !d || c.slot < 0 || (std::size_t)c.slot >= d->slots.size() || !d->slots[c.slot].valid) {
            rt.log(LIVE_EV_FAILED, c.key, c.slot, pos, 0.0, c.seq);
            break;
        }
        std::uint32_t fade;
        const std::int64_t at = boundary(c.quant, r->playing >= 0 || arrangement_audible(d, *r), fade);
        queue(rt, *r, PEND_LAUNCH, c.slot, at, fade, c.quant, (c.flags & LIVE_FLAG_LEGATO) != 0, c.seq);
        break;
    }
    case LIVE_OP_STOP: {
        LiveTrackRT* r = rt.get(c.key, false);
        if (!r || (r->playing < 0 && r->pend == PEND_NONE)) break;
        std::uint32_t fade;
        const std::int64_t at = boundary(c.quant, r->playing >= 0, fade);
        queue(rt, *r, PEND_STOP, -1, at, fade, c.quant, false, c.seq);
        break;
    }
    case LIVE_OP_SCENE: {
        std::uint32_t fade;
        const std::int64_t at = boundary(c.quant, true, fade);      // one sample for every track of the scene
        for (auto& d : g.live) {
            LiveTrackRT* r = rt.get(d.key, true);
            if (!r) continue;
            if (c.slot >= 0 && (std::size_t)c.slot < d.slots.size() && d.slots[c.slot].valid)
                queue(rt, *r, PEND_LAUNCH, c.slot, at, fade, c.quant, false, c.seq);
            else if (r->playing >= 0 || r->pend == PEND_LAUNCH)
                queue(rt, *r, PEND_STOP, -1, at, fade, c.quant, false, c.seq);
        }
        if (c.slot >= 0 && (std::size_t)c.slot < g.scene_bpm.size() && g.scene_bpm[c.slot] > 0.0)
            tempo_apply(g, rt, at, g.scene_bpm[c.slot], c.seq, pos);
        break;
    }
    case LIVE_OP_STOP_ALL: {
        std::uint32_t fade;
        const std::int64_t at = boundary(c.quant, true, fade);
        for (std::uint32_t i = 0; i < rt.n; ++i)
            if (rt.t[i].playing >= 0 || rt.t[i].pend != PEND_NONE)
                queue(rt, rt.t[i], PEND_STOP, -1, at, fade, c.quant, false, c.seq);
        break;
    }
    case LIVE_OP_BACK: {
        std::uint32_t fade;
        const std::int64_t at = boundary(0.0, true, fade);
        for (std::uint32_t i = 0; i < rt.n; ++i) {
            LiveTrackRT& r = rt.t[i];
            if ((c.key == 0 || r.key == c.key) && (r.owns || r.playing >= 0 || r.pend != PEND_NONE))
                queue(rt, r, PEND_BACK, -1, at, fade, 0.0, false, c.seq);
        }
        break;
    }
    case LIVE_OP_PANIC: {
        std::uint32_t fade;
        const std::int64_t at = boundary(0.0, true, fade);
        for (std::uint32_t i = 0; i < rt.n; ++i) {
            LiveTrackRT& r = rt.t[i];
            if (r.pend != PEND_NONE) { rt.log(LIVE_EV_CANCELLED, r.key, r.pend_slot, r.pend_at, 0.0, r.pend_seq); r.pend = PEND_NONE; }
            if (r.playing >= 0) queue(rt, r, PEND_STOP, -1, at, fade, 0.0, false, c.seq);
        }
        g.panic_block = true;                     // all notes off on every MIDI node at the start of this block
        break;
    }
    case LIVE_OP_TEMPO: {
        const std::int64_t at = c.quant == 0.0 ? pos : g.tempo.next_boundary(pos, c.quant);
        tempo_apply(g, rt, at, c.bpm, c.seq, pos);
        break;
    }
    case LIVE_OP_TEMPO_COMMIT:
        // kept for the ABI: a live change is released when a graph that already holds it is adopted (live_sync), not
        // when the project says it committed it — the graph carrying it may come later than this command (60-minute
        // soak: clearing the list here lost a second change whenever the next graph arrived after this command)
        break;
    case LIVE_OP_CANCEL: {
        LiveTrackRT* r = rt.get(c.key, false);
        if (r && r->pend != PEND_NONE) {
            rt.log(LIVE_EV_CANCELLED, r->key, r->pend_slot, r->pend_at, 0.0, r->pend_seq);
            r->pend = PEND_NONE;
        }
        break;
    }
    case LIVE_OP_RESET:
        rt.n = 0;
        rt.n_tempo = 0;
        resolve(g, rt);
        break;
    default:
        break;
    }
}

void live_sync(Graph& g, LiveRuntime& rt, std::uint64_t generation, std::int64_t pos) {
    if (rt.generation != generation) {                    // a new graph: re-apply live tempo changes, map tracks
        rt.generation = generation;
        // live tempo changes the new graph does not hold yet are re-applied; the ones it holds (compiled from the
        // project after they were committed) are released
        std::uint32_t k = 0;
        for (std::uint32_t i = 0; i < rt.n_tempo; ++i) {
            const auto t = rt.tempo[i];
            if (g.tempo.has_change(t.at, t.bpm) && k == 0) continue;
            g.tempo.change_at(t.at, t.bpm);
            rt.tempo[k++] = t;
        }
        rt.n_tempo = k;
        resolve(g, rt);
    }
    if (rt.last_end >= 0 && pos != rt.last_end) {          // loop wrap or seek: clips keep their phase
        const std::int64_t old = rt.last_end, delta = pos - old;
        for (std::uint32_t i = 0; i < rt.n; ++i) {
            LiveTrackRT& r = rt.t[i];
            if (r.playing >= 0) {
                const double el = g.tempo.beat_at(old) - r.start_beat;
                r.start += delta;
                r.start_beat = g.tempo.beat_at(pos) - el;
            }
            if (r.arr_in_at >= 0) r.arr_in_at += delta;
        }
        requantize(g, rt, pos);
    }
    rt.last_end = pos;
    LiveCmd c;
    for (int k = 0; k < 64 && rt.cmds.pop(c); ++k) apply_cmd(g, rt, c, pos);
}

// ---------------- per block ----------------
static void midi_segment(const Graph& g, LiveTrackDef& d, LiveTrackRT& r, LiveRuntime& rt, const LiveSlot& s,
                         std::int64_t a, std::int64_t b, std::int64_t pos) {
    const TempoMap& tm = g.tempo;
    const double B0 = r.start_beat;
    const double e0 = tm.beat_at(a) - B0, e1 = tm.beat_at(b) - B0;   // elapsed beats [e0, e1)
    if (!(e1 > e0)) return;
    const bool loop = midi_loops(s);
    const double first = loop ? s.loop_end_b - s.start_b : s.len_b - s.start_b;
    auto off_of = [&](double el) {
        const std::int64_t smp = tm.sample_at(B0 + el);
        return std::clamp<std::int64_t>(smp, a, b - 1) - pos;
    };
    auto emit = [&](double clip_lo, double clip_hi, double el_lo) {
        auto it = std::lower_bound(s.events.begin(), s.events.end(), clip_lo,
                                   [](const LiveBeatEvent& e, double v) { return e.beat < v; });
        for (; it != s.events.end() && it->beat < clip_hi; ++it) {
            const MidiEvent ev = it->ev;
            push_mev(d, rt, off_of(el_lo + (it->beat - clip_lo)), ev);
            note_track(r, ev);
        }
    };
    if (first > 0.0 && e0 < first) {                      // pass 0: from the start marker
        const double lo = std::max(e0, 0.0), hi = std::min(e1, first);
        if (hi > lo) emit(s.start_b + lo, s.start_b + hi, lo);
    }
    if (!loop || e1 <= first) return;
    const double L = s.loop_end_b - s.loop_start_b;
    double k = std::floor((std::max(e0, first) - first) / L);
    for (int guard = 0; guard < 4096; ++guard, k += 1.0) {
        const double ps = first + k * L;                   // elapsed beats at the start of this loop pass
        if (ps >= e1) break;
        const double lo = std::max(e0, ps), hi = std::min(e1, ps + L);
        if (ps >= e0) notes_off(d, r, rt, off_of(ps));    // loop wrap: release notes held over the loop end
        if (hi > lo) emit(s.loop_start_b + (lo - ps), s.loop_start_b + (hi - ps), lo);
    }
}

static void add_segment(const Graph& g, LiveTrackDef& d, LiveTrackRT& r, LiveRuntime& rt, std::int64_t a,
                        std::int64_t b, std::int64_t pos, bool pending_here) {
    LiveSeg s;
    s.a = a; s.b = b;
    s.slot = r.playing;
    s.start = r.start;
    s.start_beat = r.start_beat;
    s.owns = r.owns;
    if (pending_here && r.pend_fade) {
        if (r.playing >= 0) { s.fade_at = r.pend_at; s.fade_len = r.pend_fade; }
        if (!r.owns && r.pend == PEND_LAUNCH) { s.arr_out_at = r.pend_at; s.arr_out_len = r.pend_fade; }
    }
    if (r.arr_in_at >= 0 && !r.owns) {
        s.arr_in_at = r.arr_in_at; s.arr_in_len = r.arr_in_len;
        if (b >= r.arr_in_at + (std::int64_t)r.arr_in_len) r.arr_in_at = -1;
    }
    if (d.nseg < LIVE_MAX_SEGS) d.seg[d.nseg++] = s;
    else d.seg[LIVE_MAX_SEGS - 1].b = b;                   // bounded (never reached with <= 15 transitions)
    if (r.playing >= 0 && (std::size_t)r.playing < d.slots.size() && d.slots[r.playing].valid &&
        d.slots[r.playing].midi && d.midi_node >= 0)
        midi_segment(g, d, r, rt, d.slots[r.playing], a, b, pos);
}

static void transition(const Graph& g, LiveTrackDef& d, LiveTrackRT& r, LiveRuntime& rt, std::int64_t X,
                       std::int64_t pos) {
    const std::uint8_t op = r.pend;
    const std::int32_t slot = r.pend_slot;
    const std::uint32_t fade = r.pend_fade;
    const std::uint64_t seq = r.pend_seq;
    const bool legato = r.pend_legato;
    r.pend = PEND_NONE;
    r.pend_auto = false;
    const std::int64_t off = X - pos;
    const double beat = g.tempo.beat_at(X);
    if (r.playing >= 0) rt.log(LIVE_EV_STOPPED, r.key, r.playing, X, beat, seq, fade);
    notes_off(d, r, rt, off);
    if (op == PEND_LAUNCH) {
        if (!r.owns && d.midi_node >= 0) {                 // the arrangement's notes end where the session takes over
            MidiEvent e;
            e.kind = MidiKind::AllNotesOff;
            push_mev(d, rt, off, e);
        }
        r.owns = true;
        r.arr_in_at = -1;
        const bool ok = slot >= 0 && (std::size_t)slot < d.slots.size() && d.slots[slot].valid;
        if (ok) {
            if (!(legato && r.playing >= 0)) { r.start = X; r.start_beat = beat; }
            r.playing = slot;
            rt.log(LIVE_EV_STARTED, r.key, slot, X, r.start_beat, seq, 0);
            schedule_follow(g, d, r, rt);
        } else {
            r.playing = -1;
            rt.log(LIVE_EV_FAILED, r.key, slot, X, beat, seq);
        }
    } else if (op == PEND_STOP) {
        r.playing = -1;
    } else if (op == PEND_BACK) {
        r.playing = -1;
        r.owns = false;
        r.arr_in_at = X;
        r.arr_in_len = rt.declick;
        rt.log(LIVE_EV_BACK, r.key, -1, X, beat, seq);
    }
}

void live_begin_block(Graph& g, std::int64_t pos, std::uint32_t n) {
    LiveRuntime* rt = g.live_rt;
    const std::int64_t end = pos + n;
    for (auto& d : g.live) {
        d.nseg = 0;
        d.nmev = 0;
        LiveTrackRT* r = rt_of(rt, d);
        if (!r) {                                          // offline render / no engine: the arrangement plays
            LiveSeg s;
            s.a = pos; s.b = end;
            d.seg[0] = s;
            d.nseg = 1;
            continue;
        }
        std::int64_t t = pos;
        for (int guard = 0; guard < 64; ++guard) {
            const std::int64_t ne = natural_end(g, d, *r);
            std::int64_t X = NEVER;
            int what = 0;                                  // 1 pending transition, 2 natural end of a one-shot clip
            if (r->pend != PEND_NONE) { X = r->pend_at; what = 1; }
            if (ne < X) { X = ne; what = 2; }
            if (X < t) X = t;
            const std::int64_t se = std::min(X, end);
            if (se > t) add_segment(g, d, *r, *rt, t, se, pos, what == 1);
            if (what == 0 || X >= end) break;
            t = X;
            if (what == 2) {
                rt->log(LIVE_EV_ENDED, r->key, r->playing, X, g.tempo.beat_at(X), 0, 0);
                notes_off(d, *r, *rt, X - pos);
                r->playing = -1;
                if (r->pend_auto) r->pend = PEND_NONE;
            } else {
                transition(g, d, *r, *rt, X, pos);
            }
        }
    }
}

void live_render_audio(const Graph& g, const LiveTrackDef& d, std::int64_t pos, std::uint32_t n, float* const* out,
                       std::uint32_t ch) {
    (void)g; (void)n;
    for (std::uint32_t k = 0; k < d.nseg; ++k) {
        const LiveSeg& s = d.seg[k];
        if (s.slot < 0 || (std::size_t)s.slot >= d.slots.size()) continue;
        const LiveSlot& sl = d.slots[s.slot];
        if (!sl.valid || sl.midi || !sl.asset) continue;
        const Asset& as = *sl.asset;
        const float* L = as.chan(0);
        const float* R = as.channels >= 2 ? as.chan(1) : L;
        const bool loops = audio_loops(sl);
        for (std::int64_t t = s.a; t < s.b; ++t) {
            std::uint64_t p;
            const std::int64_t el = t - s.start;
            if (!audio_pos(sl, el, p)) continue;
            const std::uint64_t si = sl.reverse ? sl.src + sl.len - 1 - p : sl.src + p;
            // same expression order as the arrangement clip player, so a capture renders identically
            float gg = sl.gain;
            if (sl.fade_in && (std::uint64_t)el < sl.fade_in) gg *= (float)el / (float)sl.fade_in;
            if (!loops && sl.fade_out && sl.len - p <= sl.fade_out) gg *= (float)(sl.len - p) / (float)sl.fade_out;
            if (s.fade_len && t >= s.fade_at - (std::int64_t)s.fade_len && t < s.fade_at)
                gg *= (float)(s.fade_at - t) / (float)s.fade_len;
            const std::size_t i = (std::size_t)(t - pos);
            out[0][i] += L[si] * gg * (ch >= 2 ? sl.gl : 1.0f);
            if (ch >= 2) out[1][i] += R[si] * gg * sl.gr;
        }
    }
}

void live_gate(const LiveTrackDef& d, std::int64_t pos, std::uint32_t n, float* const* out, std::uint32_t ch) {
    (void)n;
    for (std::uint32_t k = 0; k < d.nseg; ++k) {
        const LiveSeg& s = d.seg[k];
        if (!s.owns && !s.arr_out_len && !s.arr_in_len) continue;
        for (std::int64_t t = s.a; t < s.b; ++t) {
            float gg = 1.0f;
            if (s.owns) {
                gg = 0.0f;
            } else {
                if (s.arr_out_len && t >= s.arr_out_at - (std::int64_t)s.arr_out_len && t < s.arr_out_at)
                    gg *= (float)(s.arr_out_at - t) / (float)s.arr_out_len;
                if (s.arr_in_len && t >= s.arr_in_at && t < s.arr_in_at + (std::int64_t)s.arr_in_len)
                    gg *= (float)(t - s.arr_in_at) / (float)s.arr_in_len;
            }
            if (gg != 1.0f) {
                const std::size_t i = (std::size_t)(t - pos);
                for (std::uint32_t c = 0; c < ch; ++c) out[c][i] *= gg;
            }
        }
    }
}

bool live_owned(const LiveTrackDef& d, std::int64_t t) {
    for (std::uint32_t k = 0; k < d.nseg; ++k)
        if (t >= d.seg[k].a && t < d.seg[k].b) return d.seg[k].owns;
    return false;
}

} // namespace dkpas
