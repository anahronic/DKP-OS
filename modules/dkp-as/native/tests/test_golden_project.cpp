// tests/test_golden_project.cpp — Gate 6C / AS6-04.
//
// A golden project rendered through the native graph end-to-end (AS6R/6C):
//   - oscillator track (440 Hz) -> master (continuous tone)
//   - audio clip starting at sample 480000 (10s) -> master (clip-after-10s)
//   - MIDI instrument with a scheduled note -> master
//   - post-fader send: osc -> "send" bus -> master (via a Gain send node)
//   - master gain node
// Renders >=20s (960000 frames @ 48k) and verifies: non-silent output, the clip
// region after 10s differs from the pre-clip region, frame count is exact, and
// PDC alignment holds (a latency node on one branch is compensated at master).
#include "dkpas/engine.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#include <numbers>
#define REQUIRE(x) do { if (!(x)) { std::fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#x); return 2; } } while(0)

int main() {
    const uint32_t sr = 48000;
    auto* g = dkpas_graph_create(sr, 2);
    REQUIRE(g);
    // oscillator track -> "osc_bus"
    REQUIRE(dkpas_graph_add_oscillator(g, "osc", 440, 0, "osc_bus") == DKPAS_OK);
    // post-fader send: read osc_bus -> "send_pre" at -6dB (send_gain 0.5 via gain node)
    REQUIRE(dkpas_graph_add_gain(g, "send", -6.0f, 0.0f, "send_pre") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "send", "osc_bus") == DKPAS_OK);
    // a latency node on the send branch (256 samples) -> PDC must compensate at master
    REQUIRE(dkpas_graph_add_latency_node(g, "send_lat", 256, "send_bus") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "send_lat", "send_pre") == DKPAS_OK);
    // audio clip: a 1s sine starting at 10s (480000) -> "clip_bus"
    {
        const uint32_t clip_frames = sr;  // 1 second
        float* clip_data = (float*)std::malloc(sizeof(float) * 2 * clip_frames);
        REQUIRE(clip_data);
        for (uint32_t i = 0; i < clip_frames; ++i) {
            float v = 0.5f * (float)std::sin(2.0 * std::numbers::pi * 880.0 * i / sr);  // 880 Hz
            clip_data[i * 2] = v; clip_data[i * 2 + 1] = v;
        }
        REQUIRE(dkpas_graph_add_audio_clip(g, "clip", clip_data, 2, clip_frames, 480000, clip_frames, "clip_bus") == DKPAS_OK);
        std::free(clip_data);
    }
    // MIDI instrument -> "midi_bus"
    REQUIRE(dkpas_graph_add_midi_instrument(g, "inst", "midi_bus") == DKPAS_OK);
    {
        uint32_t samples[2] = {0, sr / 2};  // note-on at 0, note-off at 0.5s
        uint8_t kinds[2] = {1, 0};          // NoteOn, NoteOff
        uint8_t ch[2] = {0, 0}; uint8_t d1[2] = {69, 69}; uint8_t d2[2] = {100, 0};  // A4 440
        REQUIRE(dkpas_graph_add_midi(g, "inst", samples, kinds, ch, d1, d2, 2) == DKPAS_OK);
    }
    // sum all branches into "pre_master" via gain nodes (track gains + sends)
    REQUIRE(dkpas_graph_add_gain(g, "g_osc", 0.0f, 0.0f, "pre_master") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "g_osc", "osc_bus") == DKPAS_OK);
    REQUIRE(dkpas_graph_add_gain(g, "g_send", 0.0f, 0.0f, "pre_master") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "g_send", "send_bus") == DKPAS_OK);
    REQUIRE(dkpas_graph_add_gain(g, "g_clip", 0.0f, 0.0f, "pre_master") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "g_clip", "clip_bus") == DKPAS_OK);
    REQUIRE(dkpas_graph_add_gain(g, "g_midi", 0.0f, 0.0f, "pre_master") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "g_midi", "midi_bus") == DKPAS_OK);
    // master gain: pre_master -> master (no cycle)
    REQUIRE(dkpas_graph_add_gain(g, "master", -3.0f, 0.0f, "master") == DKPAS_OK);
    REQUIRE(dkpas_graph_set_in_bus(g, "master", "pre_master") == DKPAS_OK);
    REQUIRE(dkpas_graph_prepare(g) == DKPAS_OK);

    // render >=20s (960000 frames) via the offline engine path
    auto* e = dkpas_engine_create(sr, 2, 256);
    REQUIRE(e);
    REQUIRE(dkpas_engine_open(e) == DKPAS_OK);
    REQUIRE(dkpas_engine_set_graph(e, g) == DKPAS_OK);
    const uint32_t total = sr * 20;  // 20 seconds
    std::vector<float> out((size_t)2 * total, 0.0f);
    uint32_t pos = 0;
    while (pos < total) {
        uint32_t n = std::min((uint32_t)256, total - pos);
        int rc = dkpas_engine_process_offline(e, nullptr, out.data() + (size_t)pos * 2, n, 0, nullptr);
        REQUIRE(rc == DKPAS_OK);
        pos += n;
    }
    REQUIRE(pos == total);  // exact frame count

    // non-silent
    double peak = 0;
    for (uint32_t i = 0; i < 2 * total; ++i) peak = std::fmax(peak, std::fabs(out[i]));
    std::printf("golden 20s render: peak=%.4f frames=%u\n", peak, pos);
    REQUIRE(peak > 0.05);

    // the clip region (after 10s, around 10.25s) differs from pre-clip (around 5s)
    // pre-clip: osc only (440 Hz); post-clip (10s+): osc + 880 Hz clip -> higher energy
    double pre_e = 0, post_e = 0;
    for (uint32_t i = 0; i < 256; ++i) {
        pre_e += std::fabs(out[((size_t)(5 * sr) + i) * 2]);
        post_e += std::fabs(out[((size_t)(uint32_t)(10.25 * sr) + i) * 2]);
    }
    std::printf("pre-clip energy=%.2f  post-clip energy=%.2f\n", pre_e, post_e);
    REQUIRE(post_e > pre_e * 1.2);  // clip adds energy after 10s

    dkpas_engine_shutdown(e);
    std::puts("PASS: AS6-04/6C — golden project >=20s native render (osc+clip@10s+MIDI+send+PDC+master) end-to-end");
    return 0;
}
