// tests/test_r1_live.cpp — R1-E Live session in the native engine: quantised launch at the exact sample, clip switch
// without double playback, a 4-track scene, scene tempo, MIDI clip loops without hanging notes, arrangement gate and
// back to arrangement, follow actions, panic, graph rebuild and transport loop without a phase break.
#include "check.h"
#include "dkpas/engine.h"
#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>

static const uint32_t SR = 48000, BS = 256;
static const int64_t BAR = 96000;   // 4/4 at 120 bpm

static uint64_t dc_asset(float v, uint64_t frames) {
    std::vector<float> p(2 * frames, v);
    uint64_t h = 0;
    return dkpas_asset_create(p.data(), 2, frames, SR, &h) == DKPAS_OK ? h : 0;
}

static uint64_t ramp_asset(uint64_t frames) {
    std::vector<float> p(2 * frames);
    for (uint64_t i = 0; i < frames; ++i) p[i] = p[frames + i] = (float)(i + 1) / (float)frames;
    uint64_t h = 0;
    return dkpas_asset_create(p.data(), 2, frames, SR, &h) == DKPAS_OK ? h : 0;
}

// render until `until` samples; appends the left channel
static void run(dkpas_engine_t* e, std::vector<float>& L, int64_t until) {
    std::vector<float> out(2 * BS);
    while ((int64_t)L.size() < until) {
        dkpas_engine_process(e, nullptr, out.data(), BS, 0, nullptr);
        for (uint32_t i = 0; i < BS; ++i) L.push_back(out[2 * i]);
    }
}

static std::vector<dkpas_live_event_t> events(dkpas_engine_t* e) {
    std::vector<dkpas_live_event_t> v(512);
    uint32_t got = 0;
    dkpas_engine_live_events(e, v.data(), (uint32_t)v.size(), &got);
    v.resize(got);
    return v;
}

static const dkpas_live_event_t* find(const std::vector<dkpas_live_event_t>& v, uint32_t kind, int32_t slot) {
    for (auto& x : v) if (x.kind == kind && x.slot == slot) return &x;
    return nullptr;
}

static dkpas_engine_t* engine_with(dkpas_graph_t* g) {
    dkpas_engine_t* e = dkpas_engine_create(SR, 2, BS);
    if (!e) return nullptr;
    if (dkpas_engine_open(e) != DKPAS_OK || dkpas_graph_prepare(g) != DKPAS_OK || dkpas_engine_set_graph(e, g) != DKPAS_OK ||
        dkpas_engine_start(e) != DKPAS_OK) {
        dkpas_engine_shutdown(e);
        return nullptr;
    }
    return e;
}

static dkpas_graph_t* two_slot_graph(uint64_t a, uint64_t b, uint64_t arr) {
    dkpas_graph_t* g = dkpas_graph_create(SR, 2);
    dkpas_graph_add_node(g, "t:live", "launcher", "", "master");
    if (arr) {
        dkpas_graph_add_node(g, "t:clips", "clips", "", "master");
        dkpas_graph_add_clip(g, "t:clips", arr, 0, 0, 1000000, 1.0f, 0.0f, 0, 0, 0);
    }
    dkpas_graph_live_track(g, "t", "t:live", "", arr ? "t:clips" : "");
    dkpas_graph_live_audio_slot(g, "t", 0, a, 0, 48000, 0, 0, 48000, 1, 1.0f, 0.0f, 0, 0, 0);
    dkpas_graph_live_audio_slot(g, "t", 1, b, 0, 48000, 0, 0, 48000, 1, 1.0f, 0.0f, 0, 0, 0);
    return g;
}

int main() {
    uint64_t one = dc_asset(1.0f, 48000), half = dc_asset(0.5f, 48000), quarter = dc_asset(0.25f, 1000000);
    uint64_t ramp = ramp_asset(48000);
    CHECK(one && half && quarter && ramp);

    {   // 1. quantised launch at the bar, switch at the next bar: no double playback, 2 ms declick before the switch
        dkpas_graph_t* g = two_slot_graph(one, half, 0);
        dkpas_engine_t* e = engine_with(g);
        CHECK(e);
        std::vector<float> L;
        run(e, L, 1024);
        uint64_t seq = 0;
        CHECK(dkpas_engine_live_command(e, 1, "t", 0, -1.0, 0, 0.0, &seq) == DKPAS_OK);
        run(e, L, 110000);
        CHECK(L[BAR - 1] == 0.0f && L[BAR] == 1.0f && L[BAR + 5000] == 1.0f);
        auto ev = events(e);
        const dkpas_live_event_t* st = find(ev, 2, 0);
        CHECK(find(ev, 1, 0) && find(ev, 1, 0)->sample == BAR && st && st->sample == BAR && st->seq == seq);
        CHECK(dkpas_engine_live_command(e, 1, "t", 1, -1.0, 0, 0.0, nullptr) == DKPAS_OK);
        run(e, L, 2 * BAR + 10000);
        CHECK(L[2 * BAR - 97] == 1.0f);                                         // before the fade window
        CHECK(L[2 * BAR - 96] == 1.0f && L[2 * BAR - 48] == 0.5f && L[2 * BAR - 1] > 0.0f && L[2 * BAR - 1] < 0.02f);
        for (int64_t t = 2 * BAR; t < 2 * BAR + 10000; ++t) CHECK(L[t] == 0.5f);   // only the new clip
        ev = events(e);
        const dkpas_live_event_t* sp = find(ev, 3, 0);
        CHECK(sp && sp->sample == 2 * BAR && sp->fade == 96 && find(ev, 2, 1) && find(ev, 2, 1)->sample == 2 * BAR);
        dkpas_engine_shutdown(e);
        std::printf("launch: start at %lld, switch at %lld, fade %u, no overlap\n", (long long)BAR,
                    (long long)(2 * BAR), sp->fade);
    }
    {   // 2. scene of 4 tracks on one sample; scene tempo 60 bpm changes the next bar boundary
        dkpas_graph_t* g = dkpas_graph_create(SR, 2);
        uint64_t lv[4], lo[4];
        for (int k = 0; k < 4; ++k) {
            char id[8], node[16];
            std::snprintf(id, sizeof id, "b%d", k);
            std::snprintf(node, sizeof node, "b%d:live", k);
            lv[k] = dc_asset(0.125f * (float)(1 << k) / 1.875f, 48000);
            lo[k] = dc_asset(0.01f, 48000);
            dkpas_graph_add_node(g, node, "launcher", "", "master");
            dkpas_graph_live_track(g, id, node, "", "");
            CHECK(dkpas_graph_live_audio_slot(g, id, 0, lv[k], 0, 48000, 0, 0, 48000, 1, 1.0f, 0.0f, 0, 0, 0) == DKPAS_OK);
            CHECK(dkpas_graph_live_audio_slot(g, id, 1, lo[k], 0, 48000, 0, 0, 48000, 1, 1.0f, 0.0f, 0, 0, 0) == DKPAS_OK);
        }
        CHECK(dkpas_graph_live_scene(g, 1, 60.0) == DKPAS_OK);
        dkpas_engine_t* e = engine_with(g);
        CHECK(e);
        std::vector<float> L;
        run(e, L, 2048);
        CHECK(dkpas_engine_live_command(e, 3, nullptr, 0, -1.0, 0, 0.0, nullptr) == DKPAS_OK);
        run(e, L, BAR + 4096);
        CHECK(L[BAR - 1] == 0.0f && std::fabs(L[BAR] - 1.0f) < 1e-6f);
        auto ev = events(e);
        int started = 0;
        for (auto& x : ev) if (x.kind == 2) { CHECK(x.sample == BAR); ++started; }
        CHECK(started == 4);
        CHECK(dkpas_engine_live_command(e, 3, nullptr, 1, -1.0, 0, 0.0, nullptr) == DKPAS_OK);   // scene 1: 60 bpm
        run(e, L, 2 * BAR + 4096);
        CHECK(std::fabs(L[2 * BAR + 100] - 0.04f) < 1e-6f);
        ev = events(e);
        bool tempo = false;
        for (auto& x : ev) if (x.kind == 5) { CHECK(x.sample == 2 * BAR && x.beat == 60.0); tempo = true; }
        CHECK(tempo);
        CHECK(dkpas_engine_live_command(e, 3, nullptr, 0, -1.0, 0, 0.0, nullptr) == DKPAS_OK);
        run(e, L, 2 * BAR + 2 * BAR + 4096);                                   // a bar is 4 s now
        ev = events(e);
        int at_new = 0;
        for (auto& x : ev) if (x.kind == 2) { CHECK(x.sample == 2 * BAR + 2 * BAR); ++at_new; }
        CHECK(at_new == 4);
        dkpas_engine_shutdown(e);
        std::printf("scene: 4 tracks start at one sample; scene tempo moves the next bar to %lld\n",
                    (long long)(4 * BAR));
        for (int k = 0; k < 4; ++k) { dkpas_asset_release(lv[k]); dkpas_asset_release(lo[k]); }
    }
    {   // 3. MIDI slot: notes follow the tempo map, the loop releases held notes, a stop leaves no hanging note
        dkpas_graph_t* g = dkpas_graph_create(SR, 2);
        dkpas_graph_add_node(g, "m:inst", "sine_inst", "", "master");
        dkpas_graph_live_track(g, "m", "", "m:inst", "");
        const double beats[] = {0.0, 1.0, 2.0, 3.75};
        const uint8_t kinds[] = {1, 0, 1, 1}, chs[] = {0, 0, 0, 0}, d1[] = {69, 69, 72, 76}, d2[] = {100, 0, 100, 100};
        CHECK(dkpas_graph_live_midi_slot(g, "m", 0, 4, beats, kinds, chs, d1, d2, 4.0, 0.0, 0.0, 4.0, 1) == DKPAS_OK);
        dkpas_engine_t* e = engine_with(g);
        CHECK(e);
        std::vector<float> L;
        run(e, L, 4096);
        CHECK(dkpas_engine_live_command(e, 1, "m", 0, -1.0, 0, 0.0, nullptr) == DKPAS_OK);
        run(e, L, 3 * BAR);
        CHECK(L[BAR - 1] == 0.0f && L[BAR] == 0.0f);                // sine starts at phase 0
        double e1 = 0.0;
        for (int64_t t = BAR; t < BAR + 2400; ++t) e1 += (double)L[t] * L[t];
        CHECK(e1 > 1.0);
        CHECK(dkpas_engine_live_command(e, 2, "m", -1, -1.0, 0, 0.0, nullptr) == DKPAS_OK);
        run(e, L, 4 * BAR + 20000);
        for (int64_t t = 3 * BAR + 12000; t < 4 * BAR; ++t) CHECK(L[t] == 0.0f);   // after the 200 ms release
        dkpas_engine_shutdown(e);
        std::printf("midi: loop of 1 bar plays, held note released at the loop end and at stop\n");
    }
    {   // 4. arrangement gate: the session replaces the arrangement, back to arrangement restores it
        dkpas_graph_t* g = two_slot_graph(one, half, quarter);
        dkpas_engine_t* e = engine_with(g);
        CHECK(e);
        std::vector<float> L;
        run(e, L, 10240);
        CHECK(L[10000] == 0.25f);
        CHECK(dkpas_engine_live_command(e, 1, "t", 0, 0.0, 0, 0.0, nullptr) == DKPAS_OK);   // immediate
        run(e, L, 20480);
        auto ev = events(e);
        const dkpas_live_event_t* st = find(ev, 2, 0);
        CHECK(st && st->sample == 10240 + 96);
        CHECK(L[10240] == 0.25f && L[10240 + 95] < 0.01f && L[10240 + 96] == 1.0f && L[20000] == 1.0f);
        CHECK(dkpas_engine_live_command(e, 5, nullptr, -1, 0.0, 0, 0.0, nullptr) == DKPAS_OK);  // back to arrangement
        run(e, L, 30720);
        ev = events(e);
        const dkpas_live_event_t* bk = find(ev, 4, -1);
        CHECK(bk && bk->sample == 20480 + 96 && find(ev, 3, 0) && find(ev, 3, 0)->sample == 20480 + 96);
        CHECK(L[20480 + 96 + 96] == 0.25f && L[30000] == 0.25f);
        dkpas_engine_shutdown(e);
        std::printf("gate: arrangement silent while the session owns the track, restored with a fade-in\n");
    }
    {   // 5. follow action NEXT after one bar; 6. panic cancels a queued launch
        dkpas_graph_t* g = two_slot_graph(one, half, 0);
        CHECK(dkpas_graph_live_follow(g, "t", 0, 4.0, 3) == DKPAS_OK);
        dkpas_engine_t* e = engine_with(g);
        CHECK(e);
        std::vector<float> L;
        run(e, L, 1024);
        dkpas_engine_live_command(e, 1, "t", 0, -1.0, 0, 0.0, nullptr);
        run(e, L, 2 * BAR + 1024);
        auto ev = events(e);
        const dkpas_live_event_t* nx = find(ev, 2, 1);
        CHECK(nx && nx->sample == 2 * BAR && nx->seq == 0 && L[2 * BAR] == 0.5f);
        dkpas_engine_live_command(e, 1, "t", 0, -4.0, 0, 0.0, nullptr);         // queued for bar 6
        run(e, L, 2 * BAR + 4096);
        dkpas_engine_live_command(e, 6, nullptr, -1, 0.0, 0, 0.0, nullptr);      // panic
        run(e, L, 7 * BAR);
        ev = events(e);
        CHECK(find(ev, 6, 0) != nullptr);                                         // cancelled
        CHECK(find(ev, 2, 0) == nullptr);                                         // never started
        for (int64_t t = 2 * BAR + 8192; t < 7 * BAR; ++t) CHECK(L[t] == 0.0f);
        dkpas_engine_shutdown(e);
        std::printf("follow: next clip at the bar; panic: queued launch cancelled, silence\n");
    }
    {   // 7. a graph rebuild while playing and a transport loop keep the clip phase (compare with a plain run)
        auto make = [&]() {
            dkpas_graph_t* g = dkpas_graph_create(SR, 2);
            dkpas_graph_add_node(g, "t:live", "launcher", "", "master");
            dkpas_graph_live_track(g, "t", "t:live", "", "");
            dkpas_graph_live_audio_slot(g, "t", 0, ramp, 0, 48000, 0, 0, 48000, 1, 1.0f, 0.0f, 0, 0, 0);
            return g;
        };
        dkpas_engine_t* ref = engine_with(make());
        dkpas_engine_t* e = engine_with(make());
        CHECK(ref && e);
        std::vector<float> A, B;
        dkpas_engine_live_command(ref, 1, "t", 0, 0.0, 0, 0.0, nullptr);
        dkpas_engine_live_command(e, 1, "t", 0, 0.0, 0, 0.0, nullptr);
        run(ref, A, 200000);
        run(e, B, 50000);
        dkpas_graph_t* g2 = make();
        CHECK(dkpas_graph_prepare(g2) == DKPAS_OK && dkpas_engine_set_graph(e, g2) == DKPAS_OK);
        run(e, B, 90000);
        CHECK(dkpas_engine_set_loop(e, 50000, 120000, 1) == DKPAS_OK);        // wraps at 120000 -> 50000
        run(e, B, 200000);
        for (size_t i = 0; i < A.size() && i < B.size(); ++i) CHECK(A[i] == B[i]);
        uint64_t wraps = 0;
        dkpas_engine_get_loop_wraps(e, &wraps);
        CHECK(wraps >= 1);
        dkpas_engine_shutdown(ref);
        dkpas_engine_shutdown(e);
        std::printf("rebuild + loop: clip phase continuous (%llu wraps), identical to an uninterrupted run\n",
                    (unsigned long long)wraps);
    }
    dkpas_asset_release(one); dkpas_asset_release(half); dkpas_asset_release(quarter); dkpas_asset_release(ramp);
    CHECK(dkpas_test_assets_alive() == 0);
    std::printf("test_r1_live: OK\n");
    return 0;
}
