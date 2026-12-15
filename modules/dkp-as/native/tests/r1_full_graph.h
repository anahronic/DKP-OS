// tests/r1_full_graph.h — a graph that uses every R1 processor type, routing feature and automation, built only
// through the C ABI. Shared by rt_instrumented_test (0 alloc/free/lock across 100k blocks) and test_r1_graph
// (sanitizers: concurrent live control and graph swaps).
#pragma once
#include "dkpas/engine.h"
#include "dkpas/params.h"
#include <cmath>
#include <cstdint>
#include <vector>

inline uint64_t r1_asset(double freq, uint32_t frames, uint32_t sr) {
    std::vector<float> pl(2 * (size_t)frames);
    for (uint32_t i = 0; i < frames; ++i) {
        float v = 0.4f * (float)std::sin(2.0 * 3.14159265358979 * freq * i / sr);
        pl[i] = v; pl[frames + i] = -v;
    }
    uint64_t h = 0;
    if (dkpas_asset_create(pl.data(), 2, frames, sr, &h) != DKPAS_OK) return 0;
    return h;
}

// returns a prepared graph or nullptr; `variant` changes a few values so swaps are audible changes
inline dkpas_graph_t* r1_full_graph(uint32_t sr, int variant = 0) {
    dkpas_graph_t* g = dkpas_graph_create(sr, 2);
    if (!g) return nullptr;
    int bad = 0;
    auto ok = [&](int rc) { if (rc != DKPAS_OK) ++bad; };
    uint64_t a1 = r1_asset(220.0 + 10 * variant, sr, sr), a2 = r1_asset(1000.0, sr / 2, sr);
    // track 1: audio clips -> EQ -> compressor (sidechain from track 2) -> pre -> strip -> master
    ok(dkpas_graph_add_node(g, "t1:clips", "clips", "", "t1:src"));
    ok(dkpas_graph_add_clip(g, "t1:clips", a1, 0, 0, sr, 0.8f, -0.2f, 480, 4800, 0));
    ok(dkpas_graph_add_clip(g, "t1:clips", a1, sr, 0, sr, 0.5f, 0.3f, 0, 0, 1));
    // R1-E: session slots on track 1 (audio, launcher + arrangement gate) and track 2 (MIDI into the synth)
    ok(dkpas_graph_add_node(g, "t1:live", "launcher", "", "t1:src"));
    ok(dkpas_graph_live_track(g, "t1", "t1:live", "", "t1:clips"));
    ok(dkpas_graph_live_audio_slot(g, "t1", 0, a1, 0, sr, 0, 0, sr / 2, 1, 0.7f, 0.1f, 64, 0, 0));
    ok(dkpas_graph_live_audio_slot(g, "t1", 1, a2, 0, sr / 2, 100, 0, 0, 0, 0.5f, -0.4f, 0, 480, 1));
    ok(dkpas_graph_live_follow(g, "t1", 0, 2.0, 8));
    ok(dkpas_graph_live_scene(g, 1, 100.0 + variant));
    ok(dkpas_graph_add_node(g, "t1:eq", "fx.eq", "t1:src", "t1:eqo"));
    ok(dkpas_graph_node_param(g, "t1:eq", DKPAS_P_EQ_BAND0 + 2, 4.0f));
    ok(dkpas_graph_node_param(g, "t1:eq", DKPAS_P_EQ_HP_ON, 1.0f));
    ok(dkpas_graph_add_node(g, "t1:comp", "fx.comp", "t1:eqo", "t1:co"));
    ok(dkpas_graph_node_param(g, "t1:comp", DKPAS_P_DYN_SIDECHAIN, 1.0f));
    ok(dkpas_graph_set_sidechain(g, "t1:comp", "t2:pre"));
    ok(dkpas_graph_add_node(g, "t1:pre", "gain", "t1:co", "t1:pre"));
    ok(dkpas_graph_add_node(g, "t1:fader", "strip", "t1:pre", "t1:post"));
    ok(dkpas_graph_add_node(g, "t1:out", "send", "t1:post", "m:src"));
    ok(dkpas_graph_add_node(g, "r1", "send", "t1:post", "ret:src"));
    ok(dkpas_graph_node_param(g, "r1", DKPAS_P_GAIN, 0.4f));
    // track 2: synth with MIDI -> saturator (4x) -> chorus -> pre -> strip -> master
    ok(dkpas_graph_add_node(g, "t2:inst", "synth", "", "t2:src"));
    {
        std::vector<int64_t> s; std::vector<uint8_t> k, c, d1, d2;
        for (int n = 0; n < 64; ++n) {
            s.push_back((int64_t)n * sr / 8); k.push_back(1); c.push_back(0); d1.push_back((uint8_t)(48 + (n * 7) % 24)); d2.push_back(100);
            s.push_back((int64_t)n * sr / 8 + sr / 10); k.push_back(0); c.push_back(0); d1.push_back((uint8_t)(48 + (n * 7) % 24)); d2.push_back(0);
        }
        s.push_back(sr * 3); k.push_back(2); c.push_back(0); d1.push_back(64); d2.push_back(127);   // sustain
        s.push_back(sr * 4); k.push_back(3); c.push_back(0); d1.push_back(0); d2.push_back(80);     // pitch bend
        ok(dkpas_graph_add_midi64(g, "t2:inst", s.data(), k.data(), c.data(), d1.data(), d2.data(), (uint32_t)s.size()));
    }
    ok(dkpas_graph_live_track(g, "t2", "", "t2:inst", ""));
    {
        const double b[6] = {0.0, 0.5, 1.0, 1.5, 2.75, 3.0};
        const uint8_t k[6] = {1, 0, 1, 0, 1, 2}, c[6] = {0, 0, 0, 0, 1, 0}, d1[6] = {60, 60, 64, 64, 67, 1},
                      d2[6] = {100, 0, 90, 0, 110, 64};
        ok(dkpas_graph_live_midi_slot(g, "t2", 0, 6, b, k, c, d1, d2, 4.0, 0.0, 0.0, 4.0, 1));
        ok(dkpas_graph_live_midi_slot(g, "t2", 1, 6, b, k, c, d1, d2, 4.0, 1.0, 0.5, 3.0, 1));
        ok(dkpas_graph_live_follow(g, "t2", 1, 3.0, 7));
    }
    ok(dkpas_graph_add_node(g, "t2:sat", "fx.saturator", "t2:src", "t2:so"));
    ok(dkpas_graph_node_param(g, "t2:sat", DKPAS_P_SAT_OVERSAMPLE, 4.0f));
    ok(dkpas_graph_add_node(g, "t2:cho", "fx.chorus", "t2:so", "t2:cho"));
    ok(dkpas_graph_add_node(g, "t2:pre", "gain", "t2:cho", "t2:pre"));
    ok(dkpas_graph_add_node(g, "t2:fader", "strip", "t2:pre", "t2:post"));
    ok(dkpas_graph_add_node(g, "t2:out", "send", "t2:post", "m:src"));
    // track 3: sampler + drum rack (pad 1 on an aux output) -> gate -> master
    ok(dkpas_graph_add_node(g, "t3:smp", "sampler", "", "t3:src"));
    ok(dkpas_graph_set_sample(g, "t3:smp", 0, a2, 60, 0, 127, 0, 127));
    ok(dkpas_graph_node_param(g, "t3:smp", DKPAS_P_SMP_LOOP, 1.0f));
    ok(dkpas_graph_add_node(g, "t3:drm", "drumrack", "", "t3:src"));
    ok(dkpas_graph_add_aux_out(g, "t3:drm", "ret:src"));
    ok(dkpas_graph_set_sample(g, "t3:drm", 0, a2, 60, 0, 127, 0, 127));
    ok(dkpas_graph_set_sample(g, "t3:drm", 1, a1, 60, 0, 127, 0, 127));
    ok(dkpas_graph_node_param(g, "t3:drm", DKPAS_P_PAD_OUT0 + 1, 1.0f));
    ok(dkpas_graph_node_param(g, "t3:drm", 0 * 4 + DKPAS_P_PAD_CHOKE, 1.0f));
    ok(dkpas_graph_node_param(g, "t3:drm", 1 * 4 + DKPAS_P_PAD_CHOKE, 1.0f));
    {
        std::vector<int64_t> s; std::vector<uint8_t> k, c, d1, d2;
        for (int n = 0; n < 40; ++n) {
            s.push_back((int64_t)n * sr / 4); k.push_back(1); c.push_back(9); d1.push_back((uint8_t)(36 + n % 2)); d2.push_back(120);
        }
        ok(dkpas_graph_add_midi64(g, "t3:drm", s.data(), k.data(), c.data(), d1.data(), d2.data(), (uint32_t)s.size()));
        for (auto& x : d1) x = (uint8_t)(60 + (&x - d1.data()) % 12);
        for (auto& x : c) x = 0;
        ok(dkpas_graph_add_midi64(g, "t3:smp", s.data(), k.data(), c.data(), d1.data(), d2.data(), (uint32_t)s.size()));
    }
    ok(dkpas_graph_add_node(g, "t3:gate", "fx.gate", "t3:src", "t3:go"));
    ok(dkpas_graph_add_node(g, "t3:pre", "gain", "t3:go", "t3:pre"));
    ok(dkpas_graph_add_node(g, "t3:fader", "strip", "t3:pre", "t3:post"));
    ok(dkpas_graph_add_node(g, "t3:out", "send", "t3:post", "m:src"));
    // return: reverb -> delay (tempo sync) -> latency node -> strip -> master
    ok(dkpas_graph_add_node(g, "ret:rev", "fx.reverb", "ret:src", "ret:ro"));
    ok(dkpas_graph_add_node(g, "ret:dly", "fx.delay", "ret:ro", "ret:do"));
    ok(dkpas_graph_node_param(g, "ret:dly", DKPAS_P_DLY_SYNC, 1.0f));
    ok(dkpas_graph_add_node(g, "ret:lat", "fx.latency", "ret:do", "ret:lo"));
    ok(dkpas_graph_node_param(g, "ret:lat", DKPAS_P_LAT_SAMPLES, 333.0f));
    ok(dkpas_graph_add_node(g, "ret:fader", "strip", "ret:lo", "ret:post"));
    ok(dkpas_graph_add_node(g, "ret:out", "send", "ret:post", "m:src"));
    // master: filter -> utility -> limiter (true peak) -> meter -> fader -> output; metronome
    ok(dkpas_graph_add_node(g, "m:flt", "fx.filter", "m:src", "m:fo"));
    ok(dkpas_graph_node_param(g, "m:flt", DKPAS_P_FLT_LFO_DEPTH, 1.0f));
    ok(dkpas_graph_add_node(g, "m:util", "fx.utility", "m:fo", "m:uo"));
    ok(dkpas_graph_add_node(g, "m:lim", "fx.limiter", "m:uo", "m:lo"));
    ok(dkpas_graph_add_node(g, "m:meter", "fx.meter", "m:lo", "m:mo"));
    ok(dkpas_graph_add_node(g, "m:fader", "gain", "m:mo", "master"));
    ok(dkpas_graph_add_node(g, "metronome", "metronome", "", "master"));
    ok(dkpas_graph_add_node(g, "m:loudness", "fx.loudness", "master", "m:loudness:out"));   // R1-F live meter
    ok(dkpas_graph_add_node(g, "osc", "osc", "", "master"));
    ok(dkpas_graph_node_param(g, "metronome", DKPAS_P_MET_LEVEL, 0.1f));
    // automation: fader gain (dB ramp), pan steps, EQ band gain, send level
    {
        int64_t p[4] = {0, (int64_t)sr, (int64_t)sr * 2, (int64_t)sr * 3};
        float gv[4] = {0.5f, 1.0f, 0.25f, 0.8f}, pv[4] = {-1.0f, 0.0f, 1.0f, 0.0f}, ev[4] = {0.0f, 6.0f, -6.0f, 0.0f};
        uint8_t sh[4] = {2, 2, 1, 0};
        ok(dkpas_graph_add_automation(g, "t1:fader", DKPAS_P_GAIN, 4, p, gv, sh));
        ok(dkpas_graph_add_automation(g, "t2:fader", DKPAS_P_PAN, 4, p, pv, nullptr));
        ok(dkpas_graph_add_automation(g, "t1:eq", DKPAS_P_EQ_BAND0 + 2, 4, p, ev, nullptr));
        ok(dkpas_graph_add_automation(g, "r1", DKPAS_P_GAIN, 4, p, gv, nullptr));
    }
    {
        int64_t ts[2] = {0, (int64_t)sr * 2};
        double bpm[2] = {120.0, 90.0 + variant};
        uint8_t num[2] = {4, 3}, den[2] = {4, 4};
        ok(dkpas_graph_set_tempo(g, 2, ts, bpm, num, den));
    }
    dkpas_asset_release(a1);
    dkpas_asset_release(a2);
    if (bad || dkpas_graph_prepare(g) != DKPAS_OK) { dkpas_graph_destroy(g); return nullptr; }
    return g;
}
